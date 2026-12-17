// Run from the app directory: node kmu_erp_austria/bmd_export/tests/test_desktop_navigation.js
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

// Fixed repository script relative to this test file; no user input.
// nosemgrep: eslint.detect-non-literal-fs-filename
const source = fs.readFileSync(path.resolve(__dirname, "../../public/js/bmd_desktop.js"), "utf8");
const icon = (extra = {}) => ({
	name: "BMD Export",
	label: "BMD Export",
	icon_type: "Link",
	link_type: "Workspace Sidebar",
	link_to: "BMD Export",
	app: "erpnext",
	hidden: 0,
	idx: 10,
	...extra,
});
const dock_row = (name, extra = {}) => ({ link_type: "Sidebar", link_to: name, ...extra });
const copy = (value) => JSON.parse(JSON.stringify(value));
const tests = [];
const test = (name, run) => tests.push({ name, run });

function run({ layout, boot = {}, storage_error = false, with_sidebar = false } = {}) {
	let stored =
		layout === undefined ? null : typeof layout === "string" ? layout : JSON.stringify(layout);
	let writes = 0;
	class Sidebar {
		refresh_dock(...args) {
			this.calls = (this.calls || 0) + 1;
			this.args = args;
			return "native-result";
		}
	}
	const frappe = {
		boot: {
			user: { name: "test@example.com" },
			bmd_export_on_desk: true,
			desktop_icons: [icon()],
			...boot,
		},
		ui: with_sidebar ? { Sidebar } : {},
	};
	const localStorage = {
		getItem(key) {
			assert.equal(key, "test@example.com:desktop");
			if (storage_error) throw new Error("Storage unavailable");
			return stored;
		},
		setItem(key, value) {
			assert.equal(key, "test@example.com:desktop");
			stored = value;
			writes++;
		},
	};
	const context = vm.createContext({ frappe, localStorage });
	vm.runInContext(source, context);
	return {
		frappe,
		Sidebar,
		layout: () => stored && JSON.parse(stored),
		raw: () => stored,
		writes: () => writes,
		reload: () => vm.runInContext(source, context),
	};
}

test("updates the cached BMD icon before session globals exist and preserves other icons", () => {
	const quality = {
		name: "Quality",
		link_to: "Quality",
		idx: 41,
		hidden: 0,
		parent_icon: "ERPNext",
	};
	const selling = { name: "Selling", hidden: 1, idx: 7 };
	const result = run({
		layout: [selling, quality, icon({ app: "kmu_erp_austria", hidden: 1, idx: 30 })],
	});
	assert.deepEqual(result.layout(), [selling, quality, icon({ idx: 41.1 })]);
	assert.equal(result.writes(), 1);
	result.reload();
	assert.equal(result.writes(), 1);
});

test("adds an enabled permitted icon after Quality without replacing the saved layout", () => {
	const quality = { name: "Quality", link_to: "Quality", idx: 9 };
	const selling = { name: "Selling", idx: 20 };
	assert.deepEqual(run({ layout: [quality, selling] }).layout(), [
		quality,
		icon({ idx: 9.1 }),
		selling,
	]);
});

test("positions BMD below the cached Quality icon after the native grid sorts by idx", () => {
	const quality = { name: "Quality", link_to: "Quality", idx: 41 };
	const other = { name: "Selling", idx: 42 };
	const result = run({ layout: [icon({ idx: 2 }), other, quality] });
	const sorted = result.layout().sort((left, right) => left.idx - right.idx);
	assert.deepEqual(sorted, [quality, icon({ idx: 41.1 }), other]);
});

test("hides disabled icons and never inserts a disabled icon", () => {
	assert.equal(
		run({ layout: [icon()], boot: { bmd_export_on_desk: false } }).layout()[0].hidden,
		1
	);
	assert.deepEqual(run({ layout: [], boot: { bmd_export_on_desk: false } }).layout(), []);
	assert.deepEqual(
		run({ layout: [], boot: { desktop_icons: [icon({ hidden: 1 })] } }).layout(),
		[]
	);
});

test("removes a stale unauthorized BMD icon while keeping unrelated cached entries", () => {
	const other = { name: "Private", link_type: "External", link: "/private", hidden: 0 };
	assert.deepEqual(run({ layout: [icon(), other], boot: { desktop_icons: [] } }).layout(), [
		other,
	]);
});

test("handles duplicates, malformed cache data, absent cache and blocked storage", () => {
	assert.deepEqual(run({ layout: [null, icon(), icon()] }).layout(), [null, icon()]);
	for (const layout of [undefined, "null", "{}", "[invalid", '"text"']) {
		assert.equal(run({ layout }).writes(), 0);
	}
	assert.equal(run({ layout: [icon()], storage_error: true }).writes(), 0);
	assert.equal(run({ layout: [icon()], boot: { desktop_icons: undefined } }).writes(), 0);
	assert.equal(run({ layout: [icon()], boot: { user: undefined } }).writes(), 0);
});

test("repositions a freshly returned native rail and retains the native call context and result", () => {
	const quality = dock_row("Quality", { icon: "quality-seal-duotone" });
	const other = dock_row("Portal", { hidden: 1 });
	const bmd = dock_row("BMD Export", { title: "BMD", hidden: 0 });
	const result = run({
		with_sidebar: true,
		boot: {
			module_sidebars: { "BMD Export": {} },
			app_data: [{ app_name: "erpnext", dock: [quality, other, bmd] }],
			dock: { erpnext: [quality, other, bmd], another_app: [other] },
		},
	});
	const sidebar = new result.Sidebar();
	assert.equal(sidebar.refresh_dock("saved"), "native-result");
	assert.deepEqual(copy(result.frappe.boot.dock.erpnext), [quality, bmd, other]);
	assert.deepEqual(copy(result.frappe.boot.app_data[0].dock), [quality, bmd, other]);
	assert.deepEqual(copy(result.frappe.boot.dock.another_app), [other]);
	assert.equal(sidebar.calls, 1);
	assert.deepEqual(copy(sidebar.args), ["saved"]);
	result.reload();
	sidebar.refresh_dock();
	assert.equal(sidebar.calls, 2);
});

test("a native redraw removes disabled or unavailable BMD and preserves a user hidden flag", () => {
	const quality = dock_row("Quality");
	for (const boot of [
		{ bmd_export_on_desk: false, module_sidebars: { "BMD Export": {} } },
		{},
	]) {
		const result = run({
			with_sidebar: true,
			boot: { dock: { erpnext: [quality, dock_row("BMD Export")] }, ...boot },
		});
		new result.Sidebar().refresh_dock();
		assert.deepEqual(copy(result.frappe.boot.dock.erpnext), [quality]);
	}
	const hidden = dock_row("BMD Export", { hidden: 1 });
	const result = run({
		with_sidebar: true,
		boot: { module_sidebars: { "BMD Export": {} }, dock: { erpnext: [quality, hidden] } },
	});
	new result.Sidebar().refresh_dock();
	assert.deepEqual(copy(result.frappe.boot.dock.erpnext), [quality, hidden]);
});

for (const { name, run } of tests) {
	run();
	console.log(`ok - ${name}`);
}
