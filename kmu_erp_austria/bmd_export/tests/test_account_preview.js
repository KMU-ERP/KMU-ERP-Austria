// Run from the app directory: node kmu_erp_austria/bmd_export/tests/test_account_preview.js
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const handlers = {};
const frappe = {
	bmd_export: {},
	provide() {},
	utils: {
		escape_html(value) {
			return String(value).replace(
				/[&<>"']/g,
				(character) =>
					({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[
						character
					])
			);
		},
		get_form_link(doctype, name) {
			return `/desk/${doctype.toLowerCase().replaceAll(" ", "-")}/${encodeURIComponent(
				name
			)}`;
		},
	},
	ui: {
		form: {
			on(doctype, events) {
				handlers[doctype] = events;
			},
		},
	},
};
const context = vm.createContext({ frappe, __: (message) => message });
vm.runInContext(
	// Fixed repository test fixture relative to __dirname; no user input.
	// nosemgrep: eslint.detect-non-literal-fs-filename
	fs.readFileSync(path.resolve(__dirname, "../../public/js/bmd_account_preview.js"), "utf8"),
	context
);

const entries = [
	{
		voucher_type: "Purchase Invoice",
		voucher_name: "ACC-PINV-00003",
		item_row: "invoice-item-1",
		item_code: "Rapid Ringklammern F222",
		erpnext_account: "3310 - Clearing - KEA",
		bmd_source_account: "5000 - Purchases - KEA",
		bmd_account: "5000",
		source_reason: "Item Default",
	},
];
const preview = (rows, extra = {}) =>
	frappe.bmd_export.render_account_preview({
		account_preview_json: JSON.stringify(rows),
		status: "Ready",
		...extra,
	});
const tests = [];
const test = (name, run) => tests.push({ name, run });

test("the preview distinguishes the original clearing account, mapped item default and BMD target", () => {
	const html = preview(entries);
	for (const text of [
		"ERPNext Invoice Account",
		"Export Mapping Account",
		"BMD Export Account",
		"3310 - Clearing - KEA",
		"5000 - Purchases - KEA",
		"Item Default",
		"ERPNext invoice postings remain unchanged.",
	]) {
		assert.ok(html.includes(text), text);
	}
	assert.match(html, /\/desk\/purchase-invoice\/ACC-PINV-00003/);
	assert.match(html, /\/desk\/item\/Rapid%20Ringklammern%20F222/);
	assert.match(html, /<td>5000<\/td>/);
});

test("ordinary invoice accounts are displayed without the stock-account explanation", () => {
	const html = preview([{ ...entries[0], bmd_source_account: null, source_reason: "Invoice" }]);
	assert.doesNotMatch(html, /ERPNext invoice postings remain unchanged/);
	assert.equal((html.match(/3310 - Clearing - KEA/g) || []).length, 2);
});

test("per-invoice snapshots use the Batch Item invoice link when rows omit it", () => {
	const { voucher_type, voucher_name, ...entry } = entries[0];
	const html = preview([entry], { voucher_type, voucher_name });
	assert.match(html, /\/desk\/purchase-invoice\/ACC-PINV-00003/);
});

test("malformed and legacy snapshots do not render misleading account details", () => {
	for (const account_preview_json of [
		undefined,
		"",
		"[",
		"null",
		"{}",
		"[]",
		'[null,12,"text",[]]',
	]) {
		const html = frappe.bmd_export.render_account_preview({
			status: "Ready",
			account_preview_json,
		});
		assert.equal(html, "");
	}
});

test("the batch shows changed-source lines while each invoice shows all its account mappings", () => {
	const ordinary = {
		...entries[0],
		item_code: "Ordinary Item",
		bmd_source_account: null,
		source_reason: "Invoice",
	};
	const batch = preview([...entries, ordinary], { doctype: "BMD Export Batch" });
	assert.doesNotMatch(batch, /Ordinary Item/);
	const invoice = preview([...entries, ordinary], { doctype: "BMD Export Batch Item" });
	assert.match(invoice, /Ordinary Item/);
	assert.equal(preview([ordinary], { doctype: "BMD Export Batch" }), "");
});

test("all snapshot values and generated links are escaped", () => {
	const payload = '"><img src=x onerror=alert(1)>';
	const html = preview([
		{
			voucher_type: "Purchase Invoice",
			voucher_name: payload,
			item_code: payload,
			erpnext_account: payload,
			bmd_source_account: payload,
			bmd_account: payload,
			source_reason: payload,
		},
	]);
	assert.doesNotMatch(html, /<img\b/);
	assert.match(html, /&lt;img src=x onerror=alert\(1\)&gt;/);
	assert.match(html, /\/desk\/purchase-invoice\/%22%3E%3Cimg/);
});

test("both forms render their saved snapshot without looking up current item defaults", () => {
	for (const doctype of ["BMD Export Batch", "BMD Export Batch Item"]) {
		let rendered;
		handlers[doctype].refresh({
			doc: { account_preview_json: JSON.stringify(entries) },
			fields_dict: {
				account_preview: {
					$wrapper: {
						html(value) {
							rendered = value;
						},
					},
				},
			},
		});
		assert.match(rendered, /5000 - Purchases - KEA/);
		assert.doesNotThrow(() => handlers[doctype].refresh({ doc: {}, fields_dict: {} }));
	}
});

let failures = 0;
for (const { name, run } of tests) {
	try {
		run();
		console.log(`PASS ${name}`);
	} catch (error) {
		failures++;
		console.error(`FAIL ${name}\n${error.stack}`);
	}
}
if (failures) process.exitCode = 1;
else console.log(`${tests.length} account preview checks passed.`);
