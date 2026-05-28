// Walks the DOM tree and attaches matching CSS declarations to each node
use std::collections::HashMap;
use crate::html::dom::{ElementData, Node, NodeType};
use crate::css::types::{Declaration, Rule, Selector, Specificity, Stylesheet, Value};

pub type PropertyMap = HashMap<String, Value>;

pub struct StyledNode<'a> {
    pub node: &'a Node,
    pub specified_values: PropertyMap,
    pub children: Vec<StyledNode<'a>>,
}

pub enum Display {
    Block,
    Inline,
    None,
}

impl<'a> StyledNode<'a> {
    pub fn value(&self, name: &str) -> Option<Value> {
        self.specified_values.get(name).cloned()
    }

    pub fn lookup(&self, name: &str, fallback: &str, default: &Value) -> Value {
        self.value(name)
            .or_else(|| self.value(fallback))
            .unwrap_or_else(|| default.clone())
    }

    pub fn display(&self) -> Display {
        match self.value("display") {
            Some(Value::Keyword(s)) => match s.as_str() {
                "block" => Display::Block,
                "none" => Display::None,
                _ => Display::Inline,
            },
            _ => Display::Inline,
        }
    }
}

pub fn style_tree<'a>(root: &'a Node, stylesheet: &Stylesheet) -> StyledNode<'a> {
    let specified_values = match root.node_type {
        NodeType::Element(ref elem) => specified_values(elem, stylesheet),
        NodeType::Text(_) => HashMap::new(),
    };
    StyledNode {
        node: root,
        specified_values,
        children: root.children.iter().map(|c| style_tree(c, stylesheet)).collect(),
    }
}

fn specified_values(elem: &ElementData, stylesheet: &Stylesheet) -> PropertyMap {
    let mut values = HashMap::new();
    let mut rules = matching_rules(elem, stylesheet);
    rules.sort_by_key(|&(spec, _)| spec);
    for (_, rule) in rules {
        for Declaration { name, value } in &rule.declarations {
            values.insert(name.clone(), value.clone());
        }
    }
    values
}

type MatchedRule<'a> = (Specificity, &'a Rule);

fn matching_rules<'a>(elem: &ElementData, stylesheet: &'a Stylesheet) -> Vec<MatchedRule<'a>> {
    stylesheet.rules.iter().filter_map(|rule| match_rule(elem, rule)).collect()
}

fn match_rule<'a>(elem: &ElementData, rule: &'a Rule) -> Option<MatchedRule<'a>> {
    rule.selectors
        .iter()
        .find(|sel| matches_selector(elem, sel))
        .map(|sel| (sel.specificity(), rule))
}

fn matches_selector(elem: &ElementData, selector: &Selector) -> bool {
    match *selector {
        Selector::Simple(ref s) => {
            if s.tag_name.iter().any(|name| *name != elem.tag_name) {
                return false;
            }
            if s.id.iter().any(|id| Some(id.as_str()) != elem.attributes.get("id").map(String::as_str)) {
                return false;
            }
            let classes = elem.classes();
            if s.class.iter().any(|cls| !classes.contains(cls.as_str())) {
                return false;
            }
            true
        }
    }
}
