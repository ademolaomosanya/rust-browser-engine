// Walks the layout tree, builds a tree-structured display list, and rasterizes it.
//
// The display list is a tree rather than a flat array so that SaveLayer nodes
// can wrap children and composite them as a unit — the key structure introduced
// in chapter 11 for opacity and blend-mode support.
use crate::css::types::{BlendMode, Color, Value};
use crate::layout::box_model::{BoxType, LayoutBox, Rect};
use super::canvas::Canvas;

/// A node in the display list tree.
pub enum DisplayItem {
    /// Draw a filled rectangle in a solid color.
    DrawRect(Color, Rect),

    /// Push an offscreen surface, render children into it, then composite the
    /// result onto the parent surface with the given opacity and blend mode.
    /// Equivalent to Skia's saveLayer / restore pair.
    SaveLayer {
        alpha: f32,
        blend: BlendMode,
        children: Vec<DisplayItem>,
    },
}

/// Entry point: build the display list and rasterize it onto a canvas.
pub fn paint(layout_root: &LayoutBox, bounds: Rect) -> Canvas {
    let items = render_layout_box(layout_root);
    let mut canvas = Canvas::new(bounds.width as usize, bounds.height as usize);
    paint_items(&items, &mut canvas);
    canvas
}

// ---------------------------------------------------------------------------
// Rasterizer
// ---------------------------------------------------------------------------

fn paint_items(items: &[DisplayItem], canvas: &mut Canvas) {
    for item in items {
        match item {
            DisplayItem::DrawRect(color, rect) => {
                canvas.paint_rect(rect.x, rect.y, rect.width, rect.height, color);
            }
            DisplayItem::SaveLayer { alpha, blend, children } => {
                // Render children into an isolated transparent surface …
                let mut surface = Canvas::new_transparent(canvas.width, canvas.height);
                paint_items(children, &mut surface);
                // … then composite the surface onto the main canvas.
                canvas.composite(&surface, *alpha, blend);
            }
        }
    }
}

// ---------------------------------------------------------------------------
// Display list builder
// ---------------------------------------------------------------------------

fn render_layout_box(layout_box: &LayoutBox) -> Vec<DisplayItem> {
    let mut items = vec![];

    // Background
    if let Some(color) = get_color(layout_box, "background") {
        items.push(DisplayItem::DrawRect(color, layout_box.dimensions.border_box()));
    }

    // Borders
    render_borders(&mut items, layout_box);

    // Children
    for child in &layout_box.children {
        items.extend(render_layout_box(child));
    }

    // Wrap in a SaveLayer if this element has opacity < 1 or a non-normal
    // blend mode — this is what creates a new compositing layer.
    let opacity = get_opacity(layout_box);
    let blend   = get_blend_mode(layout_box);
    if opacity < 1.0 || blend != BlendMode::Normal {
        vec![DisplayItem::SaveLayer { alpha: opacity, blend, children: items }]
    } else {
        items
    }
}

fn render_borders(list: &mut Vec<DisplayItem>, layout_box: &LayoutBox) {
    let color = match get_color(layout_box, "border-color") {
        Some(c) => c,
        None => return,
    };
    let d  = layout_box.dimensions;
    let bb = d.border_box();

    list.push(DisplayItem::DrawRect(color.clone(), Rect { x: bb.x, y: bb.y, width: bb.width, height: d.border.top }));
    list.push(DisplayItem::DrawRect(color.clone(), Rect { x: bb.x, y: bb.y + bb.height - d.border.bottom, width: bb.width, height: d.border.bottom }));
    list.push(DisplayItem::DrawRect(color.clone(), Rect { x: bb.x, y: bb.y, width: d.border.left, height: bb.height }));
    list.push(DisplayItem::DrawRect(color,         Rect { x: bb.x + bb.width - d.border.right, y: bb.y, width: d.border.right, height: bb.height }));
}

// ---------------------------------------------------------------------------
// CSS property helpers
// ---------------------------------------------------------------------------

fn get_color(layout_box: &LayoutBox, name: &str) -> Option<Color> {
    match layout_box.box_type {
        BoxType::BlockNode(s) | BoxType::InlineNode(s) => match s.value(name) {
            Some(Value::ColorValue(c)) => Some(c),
            _ => None,
        },
        BoxType::AnonymousBlock => None,
    }
}

fn get_opacity(layout_box: &LayoutBox) -> f32 {
    match layout_box.box_type {
        BoxType::BlockNode(s) | BoxType::InlineNode(s) => match s.value("opacity") {
            Some(Value::Number(v))    => v.clamp(0.0, 1.0),
            Some(Value::Length(v, _)) => v.clamp(0.0, 1.0),
            _ => 1.0,
        },
        _ => 1.0,
    }
}

fn get_blend_mode(layout_box: &LayoutBox) -> BlendMode {
    match layout_box.box_type {
        BoxType::BlockNode(s) | BoxType::InlineNode(s) => match s.value("mix-blend-mode") {
            Some(Value::Keyword(k)) => BlendMode::from_str(&k),
            _ => BlendMode::Normal,
        },
        _ => BlendMode::Normal,
    }
}
