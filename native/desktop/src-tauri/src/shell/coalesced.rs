//! One read in flight at a time, for reads a window repeats on every cue: a
//! caller that arrives while a read runs waits for it to end, and then the
//! callers that waited share one fresh read, begun after they asked. A burst
//! of cues therefore costs at most the read in flight and one more, and no
//! caller is answered by a read that began before it asked.
//!
//! An answer is kept only while some caller of its key still waits for it,
//! never between bursts: the next burst reads again.
use std::future::Future;
use std::sync::Mutex;
use std::sync::atomic::{AtomicU64, Ordering};

/// The last answer, the key it was read for, and the last request it serves.
struct Answered<K, V> {
    key: K,
    through: u64,
    value: V,
}

pub(crate) struct Coalesced<K, V> {
    /// Held while a read runs and while a waiter looks at its answer; tokio's
    /// lock is fair, so callers take their turn in the order they asked.
    turn: tokio::sync::Mutex<Option<Answered<K, V>>>,
    /// The number of the latest request.
    requested: AtomicU64,
    /// Callers that asked and have not been answered.
    waiting: Mutex<u64>,
}

impl<K, V> Default for Coalesced<K, V> {
    fn default() -> Self {
        Self {
            turn: tokio::sync::Mutex::new(None),
            requested: AtomicU64::new(0),
            waiting: Mutex::new(0),
        }
    }
}

/// Counts a caller as waiting until it is answered or gives up.
struct Waiting<'a>(&'a Mutex<u64>);
impl Drop for Waiting<'_> {
    fn drop(&mut self) {
        let mut waiting = self.0.lock().unwrap_or_else(|e| e.into_inner());
        *waiting = waiting.saturating_sub(1);
    }
}

impl<K: PartialEq, V: Clone> Coalesced<K, V> {
    /// The answer of `read` for `key`: of the read in flight's successor when
    /// one runs, else of a read begun now.
    pub(crate) async fn read<F, R>(&self, key: K, read: R) -> V
    where
        R: FnOnce() -> F,
        F: Future<Output = V>,
    {
        let mine = {
            let mut waiting = self.waiting.lock().unwrap_or_else(|e| e.into_inner());
            *waiting += 1;
            self.requested.fetch_add(1, Ordering::SeqCst) + 1
        };
        let waiting = Waiting(&self.waiting);
        let mut turn = self.turn.lock().await;
        let value = match turn.as_ref() {
            Some(answered) if answered.key == key && answered.through >= mine => {
                answered.value.clone()
            }
            _ => {
                // Every request made so far is answered by a read begun now.
                let through = self.requested.load(Ordering::SeqCst);
                let value = read().await;
                *turn = Some(Answered {
                    key,
                    through,
                    value: value.clone(),
                });
                value
            }
        };
        drop(waiting);
        if *self.waiting.lock().unwrap_or_else(|e| e.into_inner()) == 0 {
            *turn = None;
        }
        value
    }

    /// Forgets the answer kept for the callers still waiting.
    pub(crate) fn clear(&self) {
        if let Ok(mut turn) = self.turn.try_lock() {
            *turn = None;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Arc;
    use std::sync::atomic::AtomicUsize;
    use std::time::Duration;

    /// A read that counts itself, answers its own number, and takes `long`.
    async fn counted(reads: &AtomicUsize, long: Duration) -> usize {
        let number = reads.fetch_add(1, Ordering::SeqCst) + 1;
        tokio::time::sleep(long).await;
        number
    }

    #[tokio::test(start_paused = true)]
    async fn a_burst_while_a_read_runs_costs_one_more_read_begun_after_it() {
        let coalesced = Arc::new(Coalesced::<&str, usize>::default());
        let reads = Arc::new(AtomicUsize::new(0));
        let long = Duration::from_millis(100);
        let first = {
            let (coalesced, reads) = (coalesced.clone(), reads.clone());
            tokio::spawn(async move { coalesced.read("a", || counted(&reads, long)).await })
        };
        tokio::time::sleep(Duration::from_millis(10)).await;
        let burst: Vec<_> = (0..5)
            .map(|_| {
                let (coalesced, reads) = (coalesced.clone(), reads.clone());
                tokio::spawn(async move { coalesced.read("a", || counted(&reads, long)).await })
            })
            .collect();
        assert_eq!(first.await.unwrap(), 1);
        for waiter in burst {
            // Each asked while the first ran: the read that answers it began after.
            assert_eq!(waiter.await.unwrap(), 2);
        }
        assert_eq!(reads.load(Ordering::SeqCst), 2);
    }

    #[tokio::test(start_paused = true)]
    async fn a_read_after_the_burst_reads_again_and_keeps_nothing() {
        let coalesced = Coalesced::<&str, usize>::default();
        let reads = AtomicUsize::new(0);
        let long = Duration::from_millis(5);
        assert_eq!(coalesced.read("a", || counted(&reads, long)).await, 1);
        assert!(coalesced.turn.try_lock().unwrap().is_none());
        assert_eq!(coalesced.read("a", || counted(&reads, long)).await, 2);
    }

    #[tokio::test(start_paused = true)]
    async fn another_key_is_never_answered_by_a_shared_read() {
        let coalesced = Arc::new(Coalesced::<&str, usize>::default());
        let reads = Arc::new(AtomicUsize::new(0));
        let long = Duration::from_millis(100);
        let spawn = |key: &'static str| {
            let (coalesced, reads) = (coalesced.clone(), reads.clone());
            tokio::spawn(async move { coalesced.read(key, || counted(&reads, long)).await })
        };
        let first = spawn("a");
        tokio::time::sleep(Duration::from_millis(10)).await;
        let other = spawn("b");
        let same = spawn("a");
        assert_eq!(first.await.unwrap(), 1);
        assert_eq!(other.await.unwrap(), 2);
        // The other key's read began after this caller asked, but answers
        // another key: this caller reads for its own.
        assert_eq!(same.await.unwrap(), 3);
    }

    #[tokio::test(start_paused = true)]
    async fn a_caller_that_gives_up_leaves_the_next_one_its_own_read() {
        let coalesced = Arc::new(Coalesced::<&str, usize>::default());
        let reads = Arc::new(AtomicUsize::new(0));
        let long = Duration::from_millis(100);
        let abandoned = {
            let (coalesced, reads) = (coalesced.clone(), reads.clone());
            tokio::spawn(async move { coalesced.read("a", || counted(&reads, long)).await })
        };
        tokio::time::sleep(Duration::from_millis(10)).await;
        abandoned.abort();
        assert!(abandoned.await.unwrap_err().is_cancelled());
        assert_eq!(
            coalesced
                .read("a", || counted(&reads, Duration::from_millis(1)))
                .await,
            2
        );
        assert_eq!(*coalesced.waiting.lock().unwrap(), 0);
    }
}
