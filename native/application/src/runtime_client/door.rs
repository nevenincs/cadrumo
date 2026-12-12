//! The desktop application's attach, and its registration of the network MCP
//! door it started.
//!
//! The attach verifies a sessionless connection as the desktop application;
//! it needs no sign-in and grants no session. On that connection the desktop
//! registers the door, its direct child, by process id and platform creation
//! stamp, followed at once by the 32-byte registration secret on a secret
//! frame. The runtime holds the registration until the attach closes or a new
//! registration replaces it.

use super::connection::Connection;
use super::framing::{DOCUMENT_FRAME, SECRET_FRAME, request_id, text};
use super::refusal::Refusal;
use serde_json::{Map, Value, json};
use std::time::Instant;

/// The length of a registration secret, and of each record on the door's pipe.
pub const DOOR_SECRET_BYTES: usize = 32;

/// The request that attaches this connection as the desktop application.
fn attach_request(request_id: &str) -> Value {
    json!({"action": "application_attach", "request_id": request_id})
}

/// The registration of the door child `process_id`, born at `process_born`.
fn registration_request(request_id: &str, process_id: u32, process_born: u64) -> Value {
    json!({
        "action": "door_registration",
        "request_id": request_id,
        "process_id": process_id,
        "process_born": process_born,
    })
}

/// The request that turns the door's switch off from the attach.
fn switch_off_request(request_id: &str) -> Value {
    json!({"action": "door_switch_off", "request_id": request_id})
}

/// The switch record a `door_switch_state` reply carries.
fn switch_state(reply: &Map<String, Value>) -> Option<Map<String, Value>> {
    (text(reply, "kind") == Some("door_switch_state"))
        .then(|| reply.get("switch").and_then(Value::as_object).cloned())
        .flatten()
}

/// The registration id of a `door_registered` reply.
fn registered(reply: &Map<String, Value>) -> Option<String> {
    (text(reply, "kind") == Some("door_registered"))
        .then(|| text(reply, "registration_id"))
        .flatten()
        .map(str::to_owned)
}

impl Connection {
    /// Attaches this connection as the desktop application. A refusal ends it.
    pub fn application_attach(&self, deadline: Instant) -> Result<(), Refusal> {
        let reply = self.exchange(&attach_request(&request_id()), deadline)?;
        if text(&reply, "kind") != Some("application_attached") {
            return Err(self.fail(Refusal::InvalidFrame));
        }
        Ok(())
    }

    /// Turns the door's switch off on this attached connection, whoever is
    /// signed in, and returns the switch record as it then stands.
    pub fn door_switch_off(&self, deadline: Instant) -> Result<Map<String, Value>, Refusal> {
        let reply = self.exchange(&switch_off_request(&request_id()), deadline)?;
        switch_state(&reply).ok_or_else(|| self.fail(Refusal::InvalidFrame))
    }

    /// Registers the door this desktop started on its attached connection, and
    /// returns the registration's id. The secret follows the request without
    /// waiting for readiness: the runtime reads it as the request's own frame.
    pub fn register_door(
        &self,
        process_id: u32,
        process_born: u64,
        secret: &[u8; DOOR_SECRET_BYTES],
        deadline: Instant,
    ) -> Result<String, Refusal> {
        let request_id = request_id();
        let payload =
            serde_json::to_vec(&registration_request(&request_id, process_id, process_born))
                .map_err(|_| Refusal::InvalidFrame)?;
        let replies = self.claim(deadline)?;
        let delivered = (|| {
            self.write(DOCUMENT_FRAME, &payload, deadline)?;
            self.write(SECRET_FRAME, secret, deadline)?;
            self.reply(&replies, &request_id, deadline)
        })();
        let reply = delivered.map_err(|refusal| self.fail(refusal))?;
        registered(&reply).ok_or_else(|| self.fail(Refusal::InvalidFrame))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_frames_are_the_runtime_contracts_own() {
        assert_eq!(
            attach_request("r1"),
            json!({"action": "application_attach", "request_id": "r1"})
        );
        let registration = registration_request("r2", 4242, 133_900_000_000_000_000);
        assert_eq!(
            registration,
            json!({
                "action": "door_registration", "request_id": "r2",
                "process_id": 4242, "process_born": 133_900_000_000_000_000_u64,
            })
        );
    }

    #[test]
    fn the_switch_off_reply_carries_the_switch_record() {
        assert_eq!(
            switch_off_request("r3"),
            json!({"action": "door_switch_off", "request_id": "r3"})
        );
        let record = json!({
            "on": false, "bind": "all_interfaces", "address": null, "port": 23745, "revision": 4
        });
        let reply = |value: Value| value.as_object().unwrap().clone();
        assert_eq!(
            switch_state(&reply(
                json!({"kind": "door_switch_state", "switch": record.clone()})
            )),
            record.as_object().cloned()
        );
        assert_eq!(
            switch_state(&reply(json!({"kind": "door_registered", "switch": record}))),
            None
        );
        assert_eq!(
            switch_state(&reply(json!({"kind": "door_switch_state"}))),
            None
        );
    }

    #[test]
    fn only_a_door_registered_reply_names_a_registration() {
        let reply = |value: Value| value.as_object().unwrap().clone();
        assert_eq!(
            registered(&reply(
                json!({"kind": "door_registered", "registration_id": "g"})
            )),
            Some("g".to_owned())
        );
        assert_eq!(registered(&reply(json!({"kind": "door_registered"}))), None);
        assert_eq!(
            registered(&reply(
                json!({"kind": "application_attached", "registration_id": "g"})
            )),
            None
        );
    }
}
