// Run from the app directory: node kmu_erp_austria/bmd_export/tests/test_batch_error_overview.js
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const app = path.resolve(__dirname, "../..");
const escape_html = (value) =>
	String(value).replace(
		/[&<>"']/g,
		(character) =>
			({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[character])
	);
const frappe = {
	bmd_export: {},
	listview_settings: {},
	provide() {},
	utils: {
		escape_html,
		get_form_link(doctype, name) {
			return `/desk/${doctype.toLowerCase().replaceAll(" ", "-")}/${encodeURIComponent(
				name
			)}`;
		},
	},
};
const context = vm.createContext({ frappe, __: (message) => message });
function load(relative_path) {
	// All callers supply fixed repository test fixture paths; no user input.
	// nosemgrep: eslint.detect-non-literal-fs-filename
	vm.runInContext(fs.readFileSync(path.join(app, relative_path), "utf8"), context, {
		filename: relative_path,
	});
}
const tests = [];
function test(name, run) {
	tests.push({ name, run });
}

load("public/js/bmd_export_errors.js");

function fixture_errors() {
	const errors = [];
	for (const voucher_name of ["ACC-PINV-00001", "ACC-PINV-00002"]) {
		for (const [message, details] of [
			["Supplier mapping missing", { party_type: "Supplier", party: "BAUHAUS" }],
			[
				"Cost center mapping missing",
				{
					source_type: "Cost Center",
					source_field: "cost_center",
					source_value: "Haupt - KEA",
				},
			],
			[
				"Tax mapping missing",
				{ transaction_type: "Purchase", erp_tax_account: "VAT - KEA", rate: "20.0" },
			],
		]) {
			errors.push({
				code: "MISSING_MAPPING",
				message,
				context: {
					...details,
					invoice_name: voucher_name,
					invoice_type: "Purchase Invoice",
				},
				voucher_type: "Purchase Invoice",
				voucher_name,
			});
		}
	}
	errors.push({
		code: "AMBIGUOUS_TAX_COMPONENT",
		message: "Duplicate tax components",
		context: { component_count: 2, erp_tax_account: "VAT - KEA", rate: "20" },
		voucher_type: "Purchase Invoice",
		voucher_name: "ACC-PINV-00001",
	});
	errors.push({
		code: "ATTACHMENT_REQUIRED",
		message: "The invoice requires an attachment",
		context: {},
		voucher_type: "Purchase Invoice",
		voucher_name: "ACC-PINV-00002",
	});
	return errors;
}
function blocked_doc(overrides = {}) {
	return {
		name: "BMD-EXP-00001",
		company: "KMU ERP Austria",
		status: "Invalid",
		from_date: "2026-09-01",
		to_date: "2026-10-06",
		creation: "2026-10-06 09:00:00",
		validation_log: JSON.stringify(fixture_errors()),
		error_message: "Raw validation summary",
		...overrides,
	};
}

test("eight invoice errors produce five actionable tasks with both invoice links", () => {
	const html = frappe.bmd_export.render_errors(blocked_doc());
	assert.equal((html.match(/<li\b/g) || []).length, 5);
	assert.match(html, /Required setup before export/);
	assert.match(html, /Other validation errors/);
	for (const mapping of ["party", "dimension", "tax"]) {
		assert.ok(html.includes(`/desk/bmd-${mapping}-mapping`));
	}
	const supplier_task = html.match(
		/<li\b[^>]*><strong>Supplier mapping missing[\s\S]*?<\/li>/
	)[0];
	for (const invoice of ["ACC-PINV-00001", "ACC-PINV-00002"]) {
		assert.ok(supplier_task.includes(`/desk/purchase-invoice/${invoice}`));
	}
	const tax_component_task = html.match(
		/<li\b[^>]*><strong>Duplicate tax components[\s\S]*?<\/li>/
	)[0];
	assert.doesNotMatch(tax_component_task, /bmd-tax-mapping/);
});

test("duplicate errors and reordered context keys do not repeat tasks or invoice links", () => {
	const errors = fixture_errors();
	errors.push({
		...errors[0],
		context: Object.fromEntries(Object.entries(errors[0].context).reverse()),
	});
	const html = frappe.bmd_export.render_errors(
		blocked_doc({ validation_log: JSON.stringify(errors) })
	);
	assert.equal((html.match(/<li\b/g) || []).length, 5);
	const supplier_task = html.match(
		/<li\b[^>]*><strong>Supplier mapping missing[\s\S]*?<\/li>/
	)[0];
	assert.equal(
		(supplier_task.match(/href="\/desk\/purchase-invoice\/ACC-PINV-00001"/g) || []).length,
		1
	);
});

test("invoice names, error messages, codes and context cannot insert executable HTML", () => {
	const payload = '"><img src=x onerror=alert(1)>';
	const html = frappe.bmd_export.render_errors(
		blocked_doc({
			validation_log: JSON.stringify([
				{
					code: payload,
					message: payload,
					context: { [payload]: payload, party_type: "Supplier", party: payload },
					voucher_type: "Purchase Invoice",
					voucher_name: payload,
				},
			]),
		})
	);
	assert.doesNotMatch(html, /<img\b/);
	assert.match(html, /&lt;img src=x onerror=alert\(1\)&gt;/);
	assert.match(html, /href="\/desk\/purchase-invoice\/%22%3E%3Cimg/);
});

test("stock export account errors link to the item default and distinguish the invoice account", () => {
	for (const code of ["STOCK_ITEM_ACCOUNT_REQUIRED", "INVALID_STOCK_ITEM_ACCOUNT"]) {
		const html = frappe.bmd_export.render_errors(
			blocked_doc({
				validation_log: JSON.stringify([
					{
						code,
						message: "Review the stock item account",
						voucher_type: "Purchase Invoice",
						voucher_name: "ACC-PINV-00003",
						context: {
							item_code: "Rapid Ringklammern F222",
							erpnext_account: "5000 - Purchases - KEA",
							invoice_account: "3310 - Clearing - KEA",
							account_source: "Item Default",
						},
					},
				]),
			})
		);
		assert.match(html, /\/desk\/item\/Rapid%20Ringklammern%20F222/);
		assert.match(html, /Review Item Account Default/);
		assert.match(html, /ERPNext Invoice Account: 3310 - Clearing - KEA/);
		assert.match(html, /Export Mapping Account: 5000 - Purchases - KEA/);
		assert.doesNotMatch(html, /href="\/desk\/bmd-account-mapping"/);
	}
});

test("missing BMD mappings of stock defaults link to mappings, retaining the item and invoice context", () => {
	const html = frappe.bmd_export.render_errors(
		blocked_doc({
			validation_log: JSON.stringify([
				{
					code: "MISSING_MAPPING",
					message: "Missing account mapping",
					context: {
						erpnext_account: "5000 - Purchases - KEA",
						invoice_account: "3310 - Clearing - KEA",
						item_code: "Rapid Ringklammern F222",
						account_source: "Item Default",
					},
				},
			]),
		})
	);
	assert.match(html, /href="\/desk\/bmd-account-mapping"/);
	assert.match(html, /ERPNext Invoice Account: 3310 - Clearing - KEA/);
	assert.match(html, /Export Mapping Account: 5000 - Purchases - KEA/);
});

test("malformed or empty logs retain a visible escaped failure explanation", () => {
	for (const validation_log of [undefined, "", "[", "null", "{}", "[]"]) {
		const html = frappe.bmd_export.render_errors(
			blocked_doc({
				status: "Failed",
				validation_log,
				error_message: "Cannot export <invoice>",
			})
		);
		assert.match(html, /The export failed\./);
		assert.match(html, /Cannot export &lt;invoice&gt;/);
	}
	assert.doesNotThrow(() =>
		frappe.bmd_export.render_errors(
			blocked_doc({
				validation_log: '[null,"<img>",17,["<svg>"]]',
			})
		)
	);
	assert.doesNotMatch(
		frappe.bmd_export.render_errors(
			blocked_doc({
				validation_log: '[null,"<img>",17,["<svg>"]]',
			})
		),
		/<(?:img|svg)\b/
	);
});

test("batch list title field must refer to an actual metadata field", () => {
	const meta = JSON.parse(
		// Fixed repository metadata fixture relative to __dirname; no user input.
		// nosemgrep: eslint.detect-non-literal-fs-filename
		fs.readFileSync(
			path.join(app, "bmd_export/doctype/bmd_export_batch/bmd_export_batch.json"),
			"utf8"
		)
	);
	assert.ok(
		!meta.title_field || meta.fields.some((field) => field.fieldname === meta.title_field),
		"Frappe list Subject rendering crashes when title_field points to the implicit name field"
	);
});

const routes = [];
frappe.set_route = (...route) => routes.push(route);
load("bmd_export/doctype/bmd_export_batch/bmd_export_batch_list.js");
const settings = frappe.listview_settings["BMD Export Batch"];

test("invalid runs retain a red status indicator and status filter", () => {
	assert.deepEqual(Array.from(settings.get_indicator({ status: "Invalid" })), [
		"Invalid",
		"red",
		"status,=,Invalid",
	]);
});

test("the standard list keeps assistant navigation without loading or rendering error details", () => {
	const list = {
		page: {
			add_inner_button(label, handler) {
				list.assistant_button = { label, handler };
			},
		},
	};
	settings.onload(list);
	assert.equal(list.assistant_button.label, "BMD Export Assistant");
	list.assistant_button.handler();
	assert.equal(routes.at(-1)[0], "bmd-export-assistant");
	assert.equal(settings.refresh, undefined);
	assert.ok(!(settings.add_fields || []).includes("validation_log"));
	assert.ok(!(settings.add_fields || []).includes("error_message"));
	assert.equal(list.$bmd_error_overview, undefined);
});

async function main() {
	let failures = 0;
	for (const { name, run } of tests) {
		try {
			await run();
			console.log(`PASS ${name}`);
		} catch (error) {
			failures++;
			console.error(`FAIL ${name}\n${error.stack}`);
		}
	}
	if (failures) process.exitCode = 1;
	else console.log(`${tests.length} batch error and list regression checks passed.`);
}
main();
