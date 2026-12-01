//! What a person may choose before a run, as the status read served it: the
//! areas a run reads from AEAT, and for filed declarations the years and
//! forms its capture can take. Each year and form is served under a key the
//! host minted, stable while the session lasts; the window names its choice
//! by those keys, and a start is checked against the latest scope served.
use super::admitted::Area;
use serde::Serialize;
use serde_json::Value;
use std::collections::BTreeSet;

/// The most forms one served scope carries.
const FORM_LIMIT: usize = 256;
/// The most years one served scope carries.
const YEAR_LIMIT: usize = 64;
/// The most keys one session's book keeps.
const BOOK_LIMIT: usize = 1024;

/// The scope as the status read served it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct Served {
    pub(crate) areas: Vec<Area>,
    pub(crate) years: Vec<u16>,
    pub(crate) forms: Vec<String>,
}

/// The run area of a backend area a person may choose; none for one a run
/// does not read from AEAT.
fn area(name: &str) -> Option<Area> {
    Some(match name {
        "census" => Area::Census,
        "identity_checks" => Area::Identity,
        "notifications" => Area::Notifications,
        "iva_wallet" => Area::Iva,
        "filed_declarations" => Area::Filed,
        "expedientes" => Area::Expedientes,
        _ => return None,
    })
}

/// The scope a status read serves; none where it does not read as one.
pub(crate) fn served(status: &Value) -> Option<Served> {
    let scope = &status["status"]["selection_scope"];
    let areas = scope["areas"]
        .as_array()?
        .iter()
        .map(|name| name.as_str().and_then(area))
        .collect::<Option<Vec<_>>>()?;
    let years = status["status"]["filed_declaration_years"].as_array()?;
    let forms = scope["filed_declaration_modelos"].as_array()?;
    if years.len() > YEAR_LIMIT || forms.len() > FORM_LIMIT || areas.len() > Area::ORDER.len() {
        return None;
    }
    let years = years
        .iter()
        .map(|year| year.as_u64().and_then(|y| u16::try_from(y).ok()))
        .collect::<Option<Vec<_>>>()?;
    let forms = forms
        .iter()
        .map(|form| {
            form.as_str()
                .filter(|f| {
                    (1..=5).contains(&f.len()) && f.bytes().all(|b| b.is_ascii_alphanumeric())
                })
                .map(str::to_owned)
        })
        .collect::<Option<Vec<_>>>()?;
    let unique = |count: usize, distinct: usize| count == distinct;
    if !unique(areas.len(), areas.iter().collect::<BTreeSet<_>>().len())
        || !unique(years.len(), years.iter().collect::<BTreeSet<_>>().len())
        || !unique(forms.len(), forms.iter().collect::<BTreeSet<_>>().len())
    {
        return None;
    }
    Some(Served {
        areas,
        years,
        forms,
    })
}

/// One year a person may choose, under its key.
#[derive(Debug, PartialEq, Eq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "AeatSyncYearChoice")
)]
pub(crate) struct YearChoice {
    pub(crate) key: String,
    pub(crate) year: u16,
}
/// One form a person may choose, under its key.
#[derive(Debug, PartialEq, Eq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "AeatSyncFormChoice")
)]
pub(crate) struct FormChoice {
    pub(crate) key: String,
    pub(crate) form: String,
}
/// The years and modelos of filed declarations a person may choose.
#[derive(Debug, PartialEq, Eq, Serialize)]
#[cfg_attr(
    test,
    derive(schemars::JsonSchema),
    schemars(rename = "AeatSyncFiledScope")
)]
pub(crate) struct FiledScope {
    pub(crate) years: Vec<YearChoice>,
    pub(crate) forms: Vec<FormChoice>,
}
/// What the window is served to choose from, in the order served.
#[derive(Debug, PartialEq, Eq, Serialize)]
#[cfg_attr(test, derive(schemars::JsonSchema), schemars(rename = "AeatSyncScope"))]
pub struct Scope {
    pub(crate) areas: Vec<Area>,
    pub(crate) filed: FiledScope,
}

/// The years and forms one choice names, resolved from their keys.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct Chosen {
    pub(crate) years: BTreeSet<u16>,
    pub(crate) forms: BTreeSet<String>,
}

/// The scopes one signed-in session was served. Another session's are
/// discarded.
#[derive(Debug, Default)]
pub(crate) struct Book {
    identity: Option<Value>,
    years: Vec<u16>,
    forms: Vec<String>,
    latest: Option<Served>,
}

fn year_key(index: usize) -> String {
    format!("year-{index}")
}
fn form_key(index: usize) -> String {
    format!("form-{index}")
}
fn index_of(key: &str, prefix: &str) -> Option<usize> {
    let digits = key.strip_prefix(prefix)?;
    if digits.is_empty() || digits.len() > 4 || !digits.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    digits.parse().ok()
}

/// The index of `value` in `known`, added when new; none when the book is full.
fn mint<T: PartialEq + Clone>(known: &mut Vec<T>, value: &T, room: usize) -> Option<usize> {
    if let Some(index) = known.iter().position(|held| held == value) {
        return Some(index);
    }
    if room == 0 {
        return None;
    }
    known.push(value.clone());
    Some(known.len() - 1)
}

impl Book {
    fn bind(&mut self, identity: &Value) {
        if self.identity.as_ref() != Some(identity) {
            *self = Self {
                identity: Some(identity.clone()),
                ..Self::default()
            };
        }
    }

    pub(crate) fn clear(&mut self) {
        *self = Self::default();
    }

    /// Keeps `served` as the latest scope of `identity` and answers it under
    /// the session's keys; none when the book cannot hold its keys.
    pub(crate) fn publish(&mut self, identity: &Value, served: Served) -> Option<Scope> {
        self.bind(identity);
        let mut years = Vec::new();
        for year in &served.years {
            let room = BOOK_LIMIT.saturating_sub(self.years.len());
            let index = mint(&mut self.years, year, room)?;
            years.push(YearChoice {
                key: year_key(index),
                year: *year,
            });
        }
        let mut forms = Vec::new();
        for form in &served.forms {
            let room = BOOK_LIMIT.saturating_sub(self.forms.len());
            let index = mint(&mut self.forms, form, room)?;
            forms.push(FormChoice {
                key: form_key(index),
                form: form.clone(),
            });
        }
        let scope = Scope {
            areas: served.areas.clone(),
            filed: FiledScope { years, forms },
        };
        self.latest = Some(served);
        Some(scope)
    }

    /// The latest scope served to `identity`; none before one was served.
    pub(crate) fn latest(&self, identity: &Value) -> Option<&Served> {
        self.latest
            .as_ref()
            .filter(|_| self.identity.as_ref() == Some(identity))
    }

    /// The years and forms `years` and `forms` name for `identity`. Every key
    /// must name a value of the latest scope served, and each list must name
    /// at least one.
    pub(crate) fn resolve(
        &self,
        identity: &Value,
        years: &[String],
        forms: &[String],
    ) -> Option<Chosen> {
        let latest = self.latest(identity)?;
        let chosen_years = years
            .iter()
            .map(|key| {
                index_of(key, "year-")
                    .and_then(|index| self.years.get(index))
                    .filter(|year| latest.years.contains(year))
                    .copied()
            })
            .collect::<Option<BTreeSet<_>>>()?;
        let chosen_forms = forms
            .iter()
            .map(|key| {
                index_of(key, "form-")
                    .and_then(|index| self.forms.get(index))
                    .filter(|form| latest.forms.contains(form))
                    .cloned()
            })
            .collect::<Option<BTreeSet<_>>>()?;
        if chosen_years.is_empty() || chosen_forms.is_empty() {
            return None;
        }
        Some(Chosen {
            years: chosen_years,
            forms: chosen_forms,
        })
    }
}
