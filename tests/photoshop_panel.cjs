// Exercise both non-Node CEP runtimes without touching a Photoshop installation.
const assert = require("node:assert/strict");
const vm = require("node:vm");
const panel = require("node:fs").readFileSync(0, "utf8").split("<script>")[1].split("</script>")[0];
const hasFiles = process.argv[2] === "cep";
const files = new Map();
let now = 1700000000000, timer, interval, calls = 0, focuses = 0;
let busy = false;
const pending = [];
class Clock extends Date {
    constructor() { super(now); }
    static now() { return now; }
}
function put(name, data) { files.set(name, {data, modified: new Clock()}); }
class File {
    constructor(path) { this.name = path.split("/").pop(); }
    get exists() { return files.has(this.name); }
    get modified() { return files.get(this.name).modified; }
    remove() { files.delete(this.name); }
    open() {}
    close() {}
    read() { return files.get(this.name).data; }
    write(data) { put(this.name, data); }
}
const fs = {
    readFile(path) {
        const f = new File(path);
        return f.exists ? {err: 0, data: f.read()} : {err: 3};
    },
    stat(path) {
        const f = new File(path);
        return f.exists ? {err: 0, data: {mtime: f.modified}} : {err: 3};
    },
};
const app = {documents: [], foregroundColor: {rgb: {}}, backgroundColor: {rgb: {red: 0, green: 0, blue: 0}}};
const host = vm.createContext({Date: Clock, File, app, $: {pid: 7}});
const adobe = {
    getSystemPath: () => "C:/bridge",
    getHostEnvironment: () => ({appPid: 7}),
    evalScript(script, cb) {
        calls++;
        const run = () => cb(vm.runInContext(script, host));
        if (busy) pending.push(run);
        else run();
    },
    dispatchEvent(event) {
        if (event.type === "com.adobe.PhotoshopLoseFocus") focuses++;
    },
};
vm.runInNewContext(panel, {
    Date: Clock, window: {__adobe_cep__: adobe, cep: hasFiles ? {fs} : undefined},
    setInterval(fn, ms) { timer = fn; interval = ms; },
});
now += 3000; // past startup
function advance(ms) {
    for (let t = 0; t < ms; t += interval) {
        now += interval;
        put("client_alive.txt", String(now));
        timer();
    }
}
put("drawing.txt", "1\n");
put("cmd.txt", "a|7|0|10|20|30");
advance(100);
assert.equal(files.get("state_7.txt")?.data, "10|20|30|0|0|0|0");
const first = files.get("state_7.txt");
calls = 0;
advance(1000);
assert.ok(calls <= (hasFiles ? 0 : 10), "idle script calls during stroke: " + calls);
assert.equal(files.get("state_7.txt"), first, "polled state during stroke");
put("cmd.txt", "b|7|0|99|20|30");
put("focus_7.txt", String(now));
advance(hasFiles ? 25 : 100);
assert.equal(files.get("state_7.txt")?.data, "99|20|30|0|0|0|0");
assert.equal(focuses, 1);
app.foregroundColor.rgb.red = 42;
advance(600);
assert.equal(files.get("state_7.txt").data, "42|20|30|0|0|0|0", "stale flag blocked read-back");
advance(1400);
put("drawing.txt", "1");
put("cmd.txt", "c|8|0|50|60|70");
const beforeBeat = files.get("state_7.txt");
advance(1000);
assert.equal(files.get("panel_version_7.txt")?.data, process.argv[3]);
assert.ok(files.has("heartbeat_7.txt"));
assert.equal(files.get("state_7.txt"), beforeBeat, "heartbeat or unrelated command disturbed stroke");
assert.equal(focuses, 1);

// A busy host must not accumulate work to execute at the start of a stroke.
busy = true;
put("cmd.txt", "d|7|0|55|20|30");
advance(300);
assert.equal(pending.length, 1, "queued redundant scripts while Photoshop was busy");
busy = false;
pending.shift()();
assert.equal(files.get("state_7.txt").data, "55|20|30|0|0|0|0");
