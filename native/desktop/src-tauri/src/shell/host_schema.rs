//! The JSON schema of what one host module sends the window, written beside
//! the module so the window's TypeScript is generated from the host's own
//! serde types and never copied by hand. Each module's unit test builds its
//! schema here and keeps the committed file equal to it;
//! `scripts/host_contract.py` writes the window's module from that file.
//!
//! A schema names the types the window reads (`roots`), and may add:
//! `x-cadrumo-generics`, a generic type the host instantiates per argument
//! (`Outcome<T>`), written once with its parameter; `x-cadrumo-port`, the port
//! the window implements over the module's commands, method by method with
//! their parameters; and `x-cadrumo-commands`, the module's command catalogue,
//! each command's arguments (or a raw body) and result.
//!
//! A document the host relays unchanged is held as `serde_json::Value`; its
//! schema names, as `x-cadrumo-reference`, the window type generated from the
//! models that serve it, so the host never retypes them.

use schemars::{JsonSchema, Schema, SchemaGenerator, generate::SchemaSettings, json_schema};
use serde_json::{Map, Value, json};
use std::collections::BTreeMap;

/// One module's schema, built type by type.
pub struct HostSchema {
    generator: SchemaGenerator,
    roots: Vec<String>,
    generics: BTreeMap<String, (String, BTreeMap<String, String>)>,
    port: Option<Value>,
    commands: Option<Value>,
}

/// A method's or command's arguments: each name with its schema, in order.
pub type Arguments = Vec<(&'static str, Value)>;

impl HostSchema {
    pub fn new() -> Self {
        Self {
            generator: SchemaSettings::draft2020_12()
                .for_serialize()
                .into_generator(),
            roots: Vec::new(),
            generics: BTreeMap::new(),
            port: None,
            commands: None,
        }
    }

    /// A type the window reads by name, though no method or command returns it.
    pub fn root<T: JsonSchema>(&mut self) -> &mut Self {
        self.generator.subschema_for::<T>();
        self.roots.push(T::schema_name().into_owned());
        self
    }

    /// The schema of `T` where it is used: a reference to its definition, or
    /// the type written in place.
    pub fn of<T: JsonSchema>(&mut self) -> Value {
        serde_json::to_value(self.generator.subschema_for::<T>()).unwrap()
    }

    /// Declares the definition of `I` an instance of the generic `name`, its
    /// parameter `parameter` bound to `A`.
    pub fn instance<I: JsonSchema, A: JsonSchema>(
        &mut self,
        name: &str,
        parameter: &str,
    ) -> &mut Self {
        self.generator.subschema_for::<I>();
        self.generator.subschema_for::<A>();
        let (bound, instances) = self
            .generics
            .entry(name.to_owned())
            .or_insert_with(|| (parameter.to_owned(), BTreeMap::new()));
        assert_eq!(bound, parameter, "{name} has one parameter name");
        instances.insert(I::schema_name().into_owned(), A::schema_name().into_owned());
        self
    }

    /// A type the window sends and the host reads member by member, as
    /// headers and a raw body, rather than as one serde value: each member
    /// required, with what it says. Answers the reference to it.
    pub fn record(
        &mut self,
        name: &str,
        description: &str,
        members: Vec<(&str, Option<&str>, Value)>,
    ) -> Value {
        let required: Vec<&str> = members.iter().map(|(member, _, _)| *member).collect();
        let properties: Map<String, Value> = members
            .into_iter()
            .map(|(member, said, mut schema)| {
                if let (Some(said), Value::Object(fields)) = (said, &mut schema) {
                    fields.insert("description".into(), said.into());
                }
                (member.to_owned(), schema)
            })
            .collect();
        let previous = self.generator.definitions_mut().insert(
            name.to_owned(),
            json!({
                "description": description,
                "type": "object",
                "properties": properties,
                "required": required,
            }),
        );
        assert!(previous.is_none(), "{name} is defined once");
        json!({ "$ref": format!("#/$defs/{name}") })
    }

    /// The window's port over the module's commands.
    pub fn port(&mut self, name: &str, description: &str, methods: Vec<Value>) -> &mut Self {
        self.port = Some(json!({"name": name, "description": description, "methods": methods}));
        self
    }

    /// The module's command catalogue, as the window's command map names it.
    pub fn commands(&mut self, name: &str, description: &str, commands: Vec<Value>) -> &mut Self {
        self.commands =
            Some(json!({"name": name, "description": description, "commands": commands}));
        self
    }

    /// The schema document, as the committed file holds it.
    pub fn document(mut self) -> String {
        let definitions = self.generator.take_definitions(true);
        for root in &self.roots {
            assert!(definitions.contains_key(root), "{root} is not defined");
        }
        let mut document = Map::new();
        document.insert("$defs".into(), Value::Object(definitions));
        document.insert("roots".into(), json!(self.roots));
        if !self.generics.is_empty() {
            let generics: Vec<Value> = self
                .generics
                .into_iter()
                .map(|(name, (parameter, instances))| {
                    json!({"name": name, "parameter": parameter, "instances": instances})
                })
                .collect();
            document.insert("x-cadrumo-generics".into(), json!(generics));
        }
        if let Some(port) = self.port {
            document.insert("x-cadrumo-port".into(), port);
        }
        if let Some(commands) = self.commands {
            document.insert("x-cadrumo-commands".into(), commands);
        }
        serde_json::to_string_pretty(&Value::Object(document)).unwrap() + "\n"
    }
}

fn arguments(arguments: Arguments) -> Value {
    Value::Array(
        arguments
            .into_iter()
            .map(|(name, schema)| json!({"name": name, "schema": schema}))
            .collect(),
    )
}

/// One port method: its name, what it does, its parameters and its answer.
pub fn method(name: &str, description: &str, parameters: Arguments, result: Value) -> Value {
    json!({
        "method": name,
        "description": description,
        "parameters": arguments(parameters),
        "result": result,
    })
}

/// One command of the catalogue, with the arguments the window sends it, or
/// `None` for a command that takes a raw body.
pub fn command(name: &str, description: &str, args: Option<Arguments>, result: Value) -> Value {
    json!({
        "command": name,
        "description": description,
        "args": args.map(arguments),
        "result": result,
    })
}

/// A document the host relays unchanged, typed in the window as `name`, a
/// type of the module generated from the models that serve it.
pub fn served(name: &str) -> Schema {
    json_schema!({ "x-cadrumo-reference": name })
}

/// The schema of the literal `true`, for an argument that is sent only once
/// the person confirmed.
pub fn confirmed() -> Value {
    json!({"const": true, "type": "boolean"})
}

/// The command names a catalogue lists.
pub fn catalogued(document: &str) -> Vec<String> {
    let document: Value = serde_json::from_str(document).unwrap();
    document["x-cadrumo-commands"]["commands"]
        .as_array()
        .map(|commands| {
            commands
                .iter()
                .map(|command| command["command"].as_str().unwrap().to_owned())
                .collect()
        })
        .unwrap_or_default()
}

/// Keeps the committed schema file equal to `fresh`, writing it first when
/// `write_to` names an absolute path in the environment.
pub fn assert_current(committed: &str, fresh: &str, write_to: &str, file: &str) {
    if let Some(target) = std::env::var_os(write_to) {
        let target = std::path::PathBuf::from(target);
        assert!(target.is_absolute(), "{write_to} must be an absolute path");
        std::fs::write(&target, fresh).unwrap();
    }
    assert!(
        committed.replace("\r\n", "\n") == fresh,
        "{file} is stale: run this test with {write_to} set to its absolute path"
    );
}
