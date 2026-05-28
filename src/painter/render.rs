// Walks the layout tree, builds a display list, and paints it to a canvas
use crate::css::types::{Color, Value};
use crate::layout::box_model::{BoxType, LayoutBox, Rect};
use super::canvas::Canvas;

pub enum DisplayCommand {
    SolidColor(Color, Rect),
}

type DisplayList = Vec<DisplayCommand>;

pub fn paint(layout_root: &LayoutBox, bounds: Rect) -> Canvas {
    let list = build_display_list(layout_root);
    let mut canvas = Canvas::new(bounds.width as usize, bounds.height as usize);
    for cmd in &list {
        match cmd {
            DisplayCommand::SolidColor(color, rect) => {
                canvas.paint_rect(rect.x, rect.y, rect.width, rect.height, color);
            }
        }
    }
    canvas
}

fn build_display_list(layout_root: &LayoutBox) -> DisplayList {
    let mut list = vec![];
    render_layout_box(&mut list, layout_root);
    list
}

fn render_layout_box(list: &mut DisplayList, layout_box: &LayoutBox) {
    render_background(list, layout_box);
    render_borders(list, layout_box);
    for child in &layout_box.children {
        render_layout_box(list, child);
    }
}

fn render_background(list: &mut DisplayList, layout_box: &LayoutBox) {
    if let Some(color) = get_color(layout_box, "background") {
        list.push(DisplayCommand::SolidColor(color, layout_box.dimensions.border_box()));
    }
}

fn render_borders(list: &mut DisplayList, layout_box: &LayoutBox) {
    let color = match get_color(layout_box, "border-color") {
        Some(c) => c,
        None => return,
    };
    let d = &layout_box.dimensions;
    let bb = d.border_box();

    // top
    list.push(DisplayCommand::SolidColor(color.clone(), Rect {
        x: bb.x, y: bb.y, width: bb.width, height: d.border.top,
    }));
    // bottom
    list.push(DisplayCommand::SolidColor(color.clone(), Rect {
        x: bb.x, y: bb.y + bb.height - d.border.bottom, width: bb.width, height: d.border.bottom,
    }));
    // left
    list.push(DisplayCommand::SolidColor(color.clone(), Rect {
        x: bb.x, y: bb.y, width: d.border.left, height: bb.height,
    }));
    // right
    list.push(DisplayCommand::SolidColor(color, Rect {
        x: bb.x + bb.width - d.border.right, y: bb.y, width: d.border.right, height: bb.height,
    }));
}

fn get_color(layout_box: &LayoutBox, name: &str) -> Option<Color> {
    match layout_box.box_type {
        BoxType::BlockNode(s) | BoxType::InlineNode(s) => match s.value(name) {
            Some(Value::ColorValue(c)) => Some(c),
            _ => None,
        },
        BoxType::AnonymousBlock => None,
    }
}
