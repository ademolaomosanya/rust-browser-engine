// runtime.js — the JavaScript half of the browser's DOM bridge (Ch 9).
// `call_python` is injected by dukpy and routes to JSContext methods.

console = {
    log: function(x) { call_python("log", x); }
};

// ── Node: a JS handle to a Python Element ────────────────────────────────────
function Node(handle) { this.handle = handle; }

Node.prototype.getAttribute = function(attr) {
    return call_python("getAttribute", this.handle, attr);
};

Node.prototype.setAttribute = function(attr, value) {
    return call_python("setAttribute", this.handle, attr, value.toString());
};

Object.defineProperty(Node.prototype, 'innerHTML', {
    set: function(s) {
        call_python("innerHTML_set", this.handle, s.toString());
    },
    get: function() {                          // Ex 9-6
        return call_python("innerHTML_get", this.handle);
    }
});

Object.defineProperty(Node.prototype, 'outerHTML', {        // Ex 9-6
    get: function() { return call_python("outerHTML_get", this.handle); }
});

// Ex 9-1: immediate Element children
Object.defineProperty(Node.prototype, 'children', {
    get: function() {
        var handles = call_python("get_children", this.handle);
        return handles.map(function(h) { return new Node(h); });
    }
});

// ── document ─────────────────────────────────────────────────────────────────
document = {
    querySelectorAll: function(s) {
        var handles = call_python("querySelectorAll", s);
        return handles.map(function(h) { return new Node(h); });
    },
    // Ex 9-2: create a fresh, detached element
    createElement: function(tag) {
        return new Node(call_python("createElement", tag));
    },
    // Ex 10-3: document.cookie get/set
    get cookie() { return call_python("cookie_get"); },
    set cookie(s) { call_python("cookie_set", s.toString()); }
};

// Ex 9-2 / 9-3: tree mutation
Node.prototype.appendChild = function(child) {
    call_python("appendChild", this.handle, child.handle);
    return child;
};
Node.prototype.insertBefore = function(newNode, refNode) {
    call_python("insertBefore", this.handle, newNode.handle,
                refNode ? refNode.handle : -1);
    return newNode;
};
Node.prototype.removeChild = function(child) {     // Ex 9-3
    call_python("removeChild", this.handle, child.handle);
    return child;
};

// ── events ─────────────────────────────────────────────────────────────────
var LISTENERS = {};

function Event(type) {
    this.type = type;
    this.do_default = true;
    this.stop_propagation = false;   // Ex 9-5
}
Event.prototype.preventDefault  = function() { this.do_default = false; };
Event.prototype.stopPropagation = function() { this.stop_propagation = true; };  // Ex 9-5

Node.prototype.addEventListener = function(type, listener) {
    if (!LISTENERS[this.handle]) LISTENERS[this.handle] = {};
    var dict = LISTENERS[this.handle];
    if (!dict[type]) dict[type] = [];
    dict[type].push(listener);
};

Node.prototype.dispatchEvent = function(evt) {
    var type = evt.type;
    var handle = this.handle;
    var list = (LISTENERS[handle] && LISTENERS[handle][type]) || [];
    for (var i = 0; i < list.length; i++) {
        list[i].call(this, evt);
    }
    return evt;   // caller inspects do_default / stop_propagation
};

// ── XMLHttpRequest (Ch 10: same-origin only) ─────────────────────────────────
function XMLHttpRequest() {}
XMLHttpRequest.prototype.open = function(method, url, is_async) {
    if (is_async) throw Error("Async XHR is not supported");
    this.method = method;
    this.url = url;
};
XMLHttpRequest.prototype.send = function(body) {
    this.responseText =
        call_python("XMLHttpRequest_send", this.method, this.url, body || "");
};
