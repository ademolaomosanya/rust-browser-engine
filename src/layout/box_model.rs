// Box model: each node becomes a rectangular box with margin/border/padding/content
use crate::css::types::{Unit, Value};
use crate::style::matcher::{Display, StyledNode};

#[derive(Default, Debug, Clone, Copy)]
pub struct Rect {
    pub x: f32,
    pub y: f32,
    pub width: f32,
    pub height: f32,
}

impl Rect {
    pub fn expanded_by(self, edge: &EdgeSizes) -> Rect {
        Rect {
            x: self.x - edge.left,
            y: self.y - edge.top,
            width: self.width + edge.left + edge.right,
            height: self.height + edge.top + edge.bottom,
        }
    }
}

#[derive(Default, Debug, Clone, Copy)]
pub struct EdgeSizes {
    pub top: f32,
    pub right: f32,
    pub bottom: f32,
    pub left: f32,
}

#[derive(Default, Debug, Clone, Copy)]
pub struct Dimensions {
    pub content: Rect,
    pub padding: EdgeSizes,
    pub border: EdgeSizes,
    pub margin: EdgeSizes,
}

impl Dimensions {
    pub fn padding_box(self) -> Rect {
        self.content.expanded_by(&self.padding)
    }
    pub fn border_box(self) -> Rect {
        self.padding_box().expanded_by(&self.border)
    }
    pub fn margin_box(self) -> Rect {
        self.border_box().expanded_by(&self.margin)
    }
}

pub struct LayoutBox<'a> {
    pub dimensions: Dimensions,
    pub box_type: BoxType<'a>,
    pub children: Vec<LayoutBox<'a>>,
}

pub enum BoxType<'a> {
    BlockNode(&'a StyledNode<'a>),
    InlineNode(&'a StyledNode<'a>),
    AnonymousBlock,
}

pub fn layout_tree<'a>(node: &'a StyledNode<'a>, containing_block: Dimensions) -> LayoutBox<'a> {
    let mut root = build_layout_tree(node);
    root.layout(containing_block);
    root
}

fn build_layout_tree<'a>(node: &'a StyledNode<'a>) -> LayoutBox<'a> {
    let box_type = match node.display() {
        Display::Block => BoxType::BlockNode(node),
        Display::Inline | Display::None => BoxType::InlineNode(node),
    };
    let mut layout_box = LayoutBox { dimensions: Dimensions::default(), box_type, children: vec![] };
    for child in &node.children {
        match child.display() {
            Display::None => {}
            _ => layout_box.children.push(build_layout_tree(child)),
        }
    }
    layout_box
}

impl<'a> LayoutBox<'a> {
    fn layout(&mut self, containing: Dimensions) {
        match self.box_type {
            BoxType::BlockNode(_) | BoxType::InlineNode(_) => self.layout_block(containing),
            BoxType::AnonymousBlock => {}
        }
    }

    fn layout_block(&mut self, containing: Dimensions) {
        self.calculate_block_width(containing);
        self.calculate_block_position(containing);
        self.layout_block_children();
        self.calculate_block_height();
    }

    fn calculate_block_width(&mut self, containing: Dimensions) {
        let style = self.style_node();
        let auto = Value::Keyword("auto".to_string());
        let zero = Value::Length(0.0, Unit::Px);

        let mut width = style.value("width").unwrap_or(auto.clone());
        let mut margin_left = style.lookup("margin-left", "margin", &zero);
        let mut margin_right = style.lookup("margin-right", "margin", &zero);
        let border_left = style.lookup("border-left-width", "border-width", &zero);
        let border_right = style.lookup("border-right-width", "border-width", &zero);
        let padding_left = style.lookup("padding-left", "padding", &zero);
        let padding_right = style.lookup("padding-right", "padding", &zero);

        let fixed: f32 = [&margin_left, &margin_right, &border_left, &border_right, &padding_left, &padding_right]
            .iter().map(|v| v.to_px()).sum();
        let width_px = if width == auto { 0.0 } else { width.to_px() };
        let underflow = containing.content.width - fixed - width_px;

        match (width == auto, margin_left == auto, margin_right == auto) {
            (false, false, false) => {
                margin_right = Value::Length(margin_right.to_px() + underflow, Unit::Px);
            }
            (false, false, true) => { margin_right = Value::Length(underflow, Unit::Px); }
            (false, true, false) => { margin_left = Value::Length(underflow, Unit::Px); }
            (true, _, _) => {
                if margin_left == auto { margin_left = Value::Length(0.0, Unit::Px); }
                if margin_right == auto { margin_right = Value::Length(0.0, Unit::Px); }
                width = Value::Length(underflow.max(0.0), Unit::Px);
            }
            (false, true, true) => {
                let half = underflow / 2.0;
                margin_left = Value::Length(half, Unit::Px);
                margin_right = Value::Length(half, Unit::Px);
            }
        }

        let d = &mut self.dimensions;
        d.content.width = width.to_px();
        d.padding.left = padding_left.to_px();
        d.padding.right = padding_right.to_px();
        d.border.left = border_left.to_px();
        d.border.right = border_right.to_px();
        d.margin.left = margin_left.to_px();
        d.margin.right = margin_right.to_px();
    }

    fn calculate_block_position(&mut self, containing: Dimensions) {
        let zero = Value::Length(0.0, Unit::Px);
        let margin_top    = self.style_node().lookup("margin-top",          "margin",       &zero).to_px();
        let margin_bottom = self.style_node().lookup("margin-bottom",       "margin",       &zero).to_px();
        let border_top    = self.style_node().lookup("border-top-width",    "border-width", &zero).to_px();
        let border_bottom = self.style_node().lookup("border-bottom-width", "border-width", &zero).to_px();
        let padding_top   = self.style_node().lookup("padding-top",         "padding",      &zero).to_px();
        let padding_bottom= self.style_node().lookup("padding-bottom",      "padding",      &zero).to_px();

        let d = &mut self.dimensions;
        d.margin.top    = margin_top;
        d.margin.bottom = margin_bottom;
        d.border.top    = border_top;
        d.border.bottom = border_bottom;
        d.padding.top   = padding_top;
        d.padding.bottom= padding_bottom;

        d.content.x = containing.content.x + d.margin.left + d.border.left + d.padding.left;
        d.content.y = containing.content.y + containing.content.height
            + d.margin.top + d.border.top + d.padding.top;
    }

    fn layout_block_children(&mut self) {
        let d = &mut self.dimensions;
        for child in &mut self.children {
            child.layout(*d);
            d.content.height += child.dimensions.margin_box().height;
        }
    }

    fn calculate_block_height(&mut self) {
        if let Some(Value::Length(h, Unit::Px)) = self.style_node().value("height") {
            self.dimensions.content.height = h;
        }
    }

    fn style_node(&self) -> &StyledNode<'a> {
        match self.box_type {
            BoxType::BlockNode(n) | BoxType::InlineNode(n) => n,
            BoxType::AnonymousBlock => panic!("Anonymous block has no style node"),
        }
    }
}
