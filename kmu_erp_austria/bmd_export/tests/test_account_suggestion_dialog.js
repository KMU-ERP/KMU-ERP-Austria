// Run from the app directory: node kmu_erp_austria/bmd_export/tests/test_account_suggestion_dialog.js
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const handlers = {};
let registrations = 0;
const documents = new Map();
const calls = [];
const alerts = [];
const escape_html = (value) =>
	String(value).replace(
		/[&<>"']/g,
		(character) =>
			({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[character])
	);
const chain = {
	prop() {
		return this;
	},
	on() {
		return this;
	},
	trigger() {
		return this;
	},
};
class Dialog {
	constructor(options) {
		Object.assign(this, options);
		this.$wrapper = chain;
	}
	show() {
		this.display = true;
	}
	hide() {
		this.display = false;
	}
	get_primary_btn() {
		return chain;
	}
}
const helper = {};
const frappe = {
	provide(namespace) {
		assert.equal(namespace, "kmu_erp_austria.account_suggestion");
		return helper;
	},
	utils: { escape_html },
	ui: {
		Dialog,
		form: {
			on(doctype, events) {
				handlers[doctype] = events;
				registrations++;
			},
		},
	},
	defaults: {
		get_user_default() {
			return "A";
		},
		get_default() {
			return "EUR";
		},
	},
	model: {
		can_create() {
			return true;
		},
		can_write() {
			return true;
		},
		async set_value(doctype, name, field, value) {
			calls.push(["set_value", doctype, name, field, value]);
			documents.get(name)[field] = value;
		},
	},
	async call(options) {
		calls.push(["call", options]);
		return { message: {} };
	},
	msgprint() {},
	show_alert(options) {
		alerts.push(options);
	},
	async set_route(...route) {
		calls.push(["set_route", ...route]);
	},
};
const context = vm.createContext({
	frappe,
	__: (message) => message,
	console,
	URL,
});
// Fixed repository test fixture relative to __dirname; no user input.
// nosemgrep: eslint.detect-non-literal-fs-filename
const script = fs.readFileSync(
	path.resolve(__dirname, "../../public/js/account_suggestion_dialog.js"),
	"utf8"
);
vm.runInContext(script, context);
const tests = [];
function test(name, run) {
	tests.push({ name, run });
}
function form(doc) {
	return {
		doc,
		saves: 0,
		dirty_state: false,
		is_new() {
			return !this.doc.name;
		},
		is_dirty() {
			return this.dirty_state;
		},
		dirty() {
			this.dirty_state = true;
		},
		refresh_field() {},
		async save() {
			this.saves++;
			this.dirty_state = false;
			this.doc.name ||= "SAVED-1";
			calls.push(["save"]);
		},
		scroll_to_field(fieldname) {
			calls.push(["scroll_to_field", fieldname]);
		},
		add_child(field, values) {
			const row = { name: "NEW-DEFAULT", doctype: "Item Default", ...values };
			(this.doc[field] ||= []).push(row);
			documents.set(row.name, row);
			return row;
		},
	};
}
function invoice() {
	const row = {
		name: "ROW-1",
		doctype: "Purchase Invoice Item",
		item_code: "PAPER",
		item_name: "Paper",
		idx: 1,
		expense_account: "OLD",
		qty: 2,
		net_amount: 20,
		base_net_amount: 20,
	};
	const frm = form({
		name: "PINV-1",
		doctype: "Purchase Invoice",
		docstatus: 0,
		company: "A",
		conversion_rate: 1,
		items: [row],
		taxes: [],
	});
	documents.set(row.name, row);
	return { frm, row, input: helper.purchase_context(frm, row) };
}
const expense = { can_apply: true, can_remember: true, workflow: "expense" };
const stock = {
	can_apply: true,
	can_remember: true,
	workflow: "stock",
	application_target: "item_default",
};

test("loading the shared form script twice does not duplicate event handlers", () => {
	vm.runInContext(script, context);
	assert.equal(registrations, 2);
});

test("foreign-currency costs allocate item taxes across duplicate item codes", () => {
	const row = { item_code: "PAPER", qty: 2, net_amount: 10, base_net_amount: 20 };
	const doc = {
		conversion_rate: 2,
		items: [row, { item_code: "PAPER", net_amount: 30 }],
		taxes: [{ tax_amount: 8, item_wise_tax_detail: '{"PAPER":[20,8]}' }],
	};
	assert.equal(helper.unit_costs(doc, row).unit_net_amount, 10);
	assert.equal(helper.unit_costs(doc, row).unit_gross_amount, 12);
	for (const detail of [undefined, "[", '{"OTHER":[20,8]}']) {
		doc.taxes[0].item_wise_tax_detail = detail;
		assert.equal(
			helper.unit_costs(doc, row).unit_gross_amount,
			null,
			"Unknown item tax must not be guessed from the invoice total"
		);
	}
});

test("changing the purpose removes incompatible answers and preserves the cost", () => {
	const result = helper.merge_answers(
		{ usage: "own_use", long_term: "yes", category: "tools", purchase_cost: 50 },
		{ usage: "resale" }
	);
	assert.equal(result.usage, "resale");
	assert.equal(result.long_term, undefined);
	assert.equal(result.category, undefined);
	assert.equal(result.purchase_cost, 50);
});

test("question options keep stable values while escaping the displayed text", () => {
	const fields = helper.question_fields(
		[
			{
				fieldname: "usage",
				label: "Intended use",
				fieldtype: "Select",
				options: [{ value: "own_use", label: "Own use <img>" }],
				description: "<script>",
			},
		],
		{ usage: "own_use" }
	);
	assert.equal(fields[0].default, "own_use");
	assert.equal(fields[0].options[1].value, "own_use");
	assert.equal(fields[0].options[1].label, "Own use &lt;img&gt;");
	assert.equal(fields[0].description, "&lt;script&gt;");
});

test("item selection changes only the selected company's expense default and leaves normal Save", async () => {
	const a = {
		name: "A-DEFAULT",
		doctype: "Item Default",
		company: "A",
		expense_account: "OLD-A",
	};
	const b = {
		name: "B-DEFAULT",
		doctype: "Item Default",
		company: "B",
		expense_account: "OLD-B",
	};
	documents.set(a.name, a);
	documents.set(b.name, b);
	const frm = form({ name: "PAPER", item_defaults: [a, b] });
	await helper.apply_selection(
		frm,
		null,
		{ doctype: "Item", company: "A" },
		expense,
		"NEW-A",
		false
	);
	assert.equal(a.expense_account, "NEW-A");
	assert.equal(b.expense_account, "OLD-B");
	assert.equal(frm.is_dirty(), true);
	assert.equal(frm.saves, 0);
});

test("stock and asset workflows cannot change a form or call the remember API", async () => {
	for (const workflow of ["stock", "asset"]) {
		const { frm, row, input } = invoice();
		const before = calls.length;
		await assert.rejects(
			helper.apply_selection(frm, row, input, { can_apply: false, workflow }, "NEW", true),
			/stock or asset/
		);
		assert.equal(row.expense_account, "OLD");
		assert.equal(calls.length, before);
	}
});

test("a stock item can set a consumption default without changing stock or asset settings", async () => {
	const frm = form({
		name: "RAPID-RINGS",
		doctype: "Item",
		is_stock_item: 1,
		is_fixed_asset: 0,
		item_defaults: [],
	});
	const input = helper.item_context(frm, "A");
	const before = calls.length;
	const outcome = await helper.apply_selection(frm, null, input, stock, "5000", false);
	assert.equal(frm.doc.item_defaults[0].expense_account, "5000");
	assert.equal(frm.doc.item_defaults[0].company, "A");
	assert.equal(frm.doc.is_stock_item, 1);
	assert.equal(frm.doc.is_fixed_asset, 0);
	assert.equal(frm.is_dirty(), true);
	assert.equal(frm.saves, 0);
	assert.equal(outcome.applied, true);
	assert.equal(calls.slice(before).filter((call) => call[0] === "call").length, 0);
});

test("a stock invoice saves the consumption default without touching or saving the invoice", async () => {
	const { frm, row, input } = invoice();
	row.expense_account = "3310";
	const stock_input = helper.purchase_context(frm, row);
	const original = frappe.call;
	const before = JSON.stringify(frm.doc);
	const first_event = calls.length;
	frappe.call = async (options) => {
		calls.push(["call", options]);
		return { message: { remembered: true, applied: false } };
	};
	try {
		const outcome = await helper.apply_selection(frm, row, stock_input, stock, "5000", false);
		const events = calls.slice(first_event);
		assert.equal(events.length, 1);
		assert.equal(events[0][0], "call");
		assert.equal(
			events[0][1].method,
			"kmu_erp_austria.bmd_export.suggestion_api.remember_stock_consumption_account"
		);
		assert.equal(events[0][1].args.company, "A");
		assert.equal(events[0][1].args.item_code, input.item_code);
		assert.equal(events[0][1].args.account, "5000");
		assert.equal(JSON.stringify(frm.doc), before);
		assert.equal(frm.is_dirty(), false);
		assert.equal(frm.saves, 0);
		assert.equal(outcome.applied, false);
		assert.equal(outcome.remembered, true);
		assert.match(outcome.message, /invoice account has not changed/);
	} finally {
		frappe.call = original;
	}
});

test("stock suggestions require the item-default target and write access before making a request", async () => {
	const { frm, row, input } = invoice();
	const first_event = calls.length;
	await assert.rejects(
		helper.apply_selection(
			frm,
			row,
			input,
			{ ...stock, application_target: "invoice" },
			"5000",
			false
		),
		/stock or asset/
	);
	await assert.rejects(
		helper.apply_selection(frm, row, input, { ...stock, can_remember: false }, "5000", false),
		/cannot be saved/
	);
	assert.equal(calls.length, first_event);
	assert.equal(row.expense_account, "OLD");
});

test("a failed stock-default request cannot report a saved default or alter the invoice", async () => {
	const { frm, row, input } = invoice();
	const before = JSON.stringify(frm.doc);
	await assert.rejects(
		helper.apply_selection(frm, row, input, stock, "5000", false),
		/could not be saved/
	);
	assert.equal(JSON.stringify(frm.doc), before);
	assert.equal(frm.saves, 0);
	assert.equal(frm.is_dirty(), false);
});

test("the stock result separates the consumption default from the invoice clearing account", () => {
	const { frm, row, input } = invoice();
	const wizard = new helper.AccountSuggestionDialog(frm, input, row);
	wizard.result = {
		...stock,
		current_account: "5300",
		invoice_account: "3310",
		existing_source: "item",
		suggestions: [{ account: "5000", reason: "Materials", source: "rule" }],
	};
	wizard.show_result();
	assert.equal(wizard.dialog.primary_action_label, "Save the item consumption account");
	assert.match(wizard.dialog.fields[0].options, /Current consumption account.*5300/);
	assert.match(wizard.dialog.fields[0].options, /Invoice account.*3310/);
	assert.equal(wizard.dialog.fields[1].label, "Consumption expense account");
	assert.equal(wizard.dialog.fields[1].default, "5000");
	assert.equal(
		wizard.dialog.fields.some((field) => field.fieldname === "remember"),
		false
	);
});

test("the purchase overview reports a saved stock default instead of an applied invoice account", async () => {
	const { frm, row } = invoice();
	const buttons = [];
	frm.add_custom_button = (label, action) => buttons.push(action);
	handlers["Purchase Invoice"].refresh(frm);
	const original = frappe.call;
	frappe.call = async (options) =>
		options.method.endsWith("remember_stock_consumption_account")
			? { message: { remembered: true, applied: false } }
			: {
					message: {
						...stock,
						suggestions: [{ account: "5000", reason: "Materials", source: "rule" }],
						ai_status: "disabled",
					},
			  };
	try {
		buttons[0]();
		await frm.__account_suggestion_dialog.primary_action({ position: row.name });
		await frm.__account_suggestion_dialog.primary_action({});
		await frm.__account_suggestion_dialog.primary_action({ account: "5000" });
		assert.match(frm.__account_suggestion_dialog.fields[0].options, /Item default saved/);
		assert.doesNotMatch(frm.__account_suggestion_dialog.fields[0].options, />Applied</);
		assert.equal(row.expense_account, "OLD");
		assert.equal(frm.saves, 0);
	} finally {
		frappe.call = original;
	}
});

test("reviewing a stock item highlights its setting and confirms that no account was changed", async () => {
	const frm = form({
		name: "RAPID-RINGS",
		doctype: "Item",
		is_stock_item: 1,
		item_defaults: [],
	});
	const wizard = new helper.AccountSuggestionDialog(frm, helper.item_context(frm, "A"));
	wizard.result = {
		workflow: "stock",
		can_apply: false,
		suggestions: [],
		ai_status: "disabled",
	};
	const before = JSON.stringify(frm.doc);
	const first_event = calls.length;
	wizard.show_result();
	assert.equal(wizard.dialog.primary_action_label, "Show stock settings");
	assert.match(wizard.dialog.fields[0].options, /has not changed or saved an account/);
	assert.doesNotMatch(wizard.dialog.fields[0].options, /select an expense account manually/);
	await wizard.dialog.primary_action({});
	assert.deepEqual(calls.slice(first_event), [["scroll_to_field", "is_stock_item"]]);
	assert.match(alerts.at(-1).message, /has not changed or saved an account/);
	assert.equal(wizard.dialog.display, false);
	assert.equal(JSON.stringify(frm.doc), before);
	assert.equal(frm.saves, 0);
	assert.equal(frm.is_dirty(), false);
});

test("an unsaved item can show its asset setting without saving or navigating away", async () => {
	const frm = form({ doctype: "Item", is_stock_item: 0, is_fixed_asset: 0, item_defaults: [] });
	const wizard = new helper.AccountSuggestionDialog(frm, helper.item_context(frm, "A"));
	wizard.result = { workflow: "asset", can_apply: false, suggestions: [] };
	const first_event = calls.length;
	wizard.show_result();
	assert.equal(wizard.dialog.primary_action_label, "Show asset settings");
	await wizard.dialog.primary_action({});
	assert.deepEqual(calls.slice(first_event), [["scroll_to_field", "is_fixed_asset"]]);
	assert.equal(frm.doc.is_fixed_asset, 0);
	assert.equal(frm.saves, 0);
	assert.equal(frm.doc.item_defaults.length, 0);
});

test("reviewing a stock position opens the selected item at its stock setting without changing the invoice", async () => {
	const { frm, row, input } = invoice();
	const wizard = new helper.AccountSuggestionDialog(frm, input, row);
	wizard.result = { workflow: "stock", can_apply: false, suggestions: [] };
	const before = JSON.stringify(frm.doc);
	const first_event = calls.length;
	wizard.show_result();
	assert.equal(wizard.dialog.primary_action_label, "Open item settings");
	await wizard.dialog.primary_action({});
	assert.deepEqual(calls.slice(first_event), [["set_route", "Form", "Item", "PAPER"]]);
	assert.equal(frappe.route_options.scroll_to, "is_stock_item");
	assert.equal(JSON.stringify(frm.doc), before);
	assert.equal(frm.saves, 0);
	assert.equal(frm.is_dirty(), false);
});

test("changes to invoice costs or item workflow invalidate a previous suggestion", async () => {
	const { frm, row, input } = invoice();
	row.base_net_amount = 2000;
	const before = calls.length;
	await assert.rejects(
		helper.apply_selection(frm, row, input, expense, "GWG", false),
		/has changed/
	);
	assert.equal(row.expense_account, "OLD");
	assert.equal(calls.length, before);
	const item = form({
		name: "TOOL",
		item_code: "TOOL",
		is_stock_item: 0,
		is_fixed_asset: 0,
		item_defaults: [],
	});
	const item_input = helper.item_context(item, "A");
	item.doc.is_stock_item = 1;
	await assert.rejects(
		helper.apply_selection(item, null, item_input, expense, "GWG", false),
		/has changed/
	);
	assert.equal(item.doc.item_defaults.length, 0);
	assert.ok(
		!JSON.stringify(input).includes("_form_state"),
		"The client form snapshot must not be sent to the API or AI"
	);
});

test("invoice-only acceptance changes one position without saving or changing item defaults", async () => {
	const { frm, row, input } = invoice();
	const before = calls.length;
	const result = await helper.apply_selection(frm, row, input, expense, "NEW", false);
	assert.equal(row.expense_account, "NEW");
	assert.equal(frm.saves, 0);
	assert.equal(result.applied, true);
	assert.equal(calls.slice(before).filter((call) => call[0] === "call").length, 0);
});

test("remembering verifies the saved invoice before sending the item-default request", async () => {
	const { frm, row, input } = invoice();
	const before = calls.length;
	const result = await helper.apply_selection(frm, row, input, expense, "NEW", true);
	const events = calls.slice(before);
	assert.equal(events[0][0], "set_value");
	assert.equal(events[1][0], "save");
	assert.equal(events[2][0], "call");
	assert.equal(events[2][1].args.invoice_name, "PINV-1");
	assert.equal(events[2][1].args.invoice_row, "ROW-1");
	assert.equal(result.remembered, true);
});

test("ERPNext overriding the saved account prevents an incorrect item default", async () => {
	const { frm, row, input } = invoice();
	frm.save = async () => {
		frm.dirty_state = false;
		row.expense_account = "3310";
	};
	const before = calls.length;
	await assert.rejects(
		helper.apply_selection(frm, row, input, expense, "NEW", true),
		/different account/
	);
	assert.equal(calls.slice(before).filter((call) => call[0] === "call").length, 0);
});

test("a failed item-default request reports that the invoice is already saved", async () => {
	const { frm, row, input } = invoice();
	const original = frappe.call;
	frappe.call = async () => {
		throw new Error("permission denied");
	};
	try {
		const outcome = await helper.apply_selection(frm, row, input, expense, "NEW", true);
		assert.equal(outcome.applied, true);
		assert.equal(outcome.remembered, false);
		assert.equal(frm.saves, 1);
		assert.match(outcome.message, /invoice was saved/);
	} finally {
		frappe.call = original;
	}
});

test("the wizard follows server questions and re-evaluates corrected answers", async () => {
	const original = frappe.call;
	frappe.call = async (options) => {
		const answers = JSON.parse(options.args.answers_json);
		const questions = !answers.usage
			? [
					{
						fieldname: "usage",
						label: "Use",
						fieldtype: "Select",
						options: [
							{ value: "own_use", label: "Own use" },
							{ value: "consumption", label: "Consumption" },
						],
					},
			  ]
			: answers.usage === "own_use" && !answers.long_term
			? [
					{
						fieldname: "long_term",
						label: "Long term",
						fieldtype: "Select",
						options: [{ value: "yes", label: "Yes" }],
					},
			  ]
			: [];
		return {
			message: {
				...expense,
				questions,
				suggestions: [
					{
						account: answers.usage === "own_use" ? "GWG" : "CONSUMPTION",
						reason: "Rule",
						source: "rule",
					},
				],
				ai_status: "disabled",
			},
		};
	};
	try {
		const { frm, row, input } = invoice();
		const wizard = new helper.AccountSuggestionDialog(frm, input, row);
		await wizard.start();
		await wizard.dialog.primary_action({});
		assert.equal(wizard.dialog.fields[1].fieldname, "usage");
		await wizard.dialog.primary_action({ usage: "own_use" });
		assert.equal(wizard.dialog.fields[1].fieldname, "long_term");
		await wizard.dialog.primary_action({ long_term: "yes" });
		assert.equal(wizard.dialog.fields[1].default, "GWG");
		wizard.dialog.secondary_action();
		wizard.dialog.secondary_action();
		assert.equal(wizard.dialog.fields[1].fieldname, "usage");
		assert.equal(wizard.dialog.fields[1].default, "own_use");
		await wizard.dialog.primary_action({ usage: "consumption" });
		assert.equal(wizard.answers.long_term, undefined);
		assert.equal(wizard.dialog.fields[1].default, "CONSUMPTION");
		assert.equal(
			row.expense_account,
			"OLD",
			"Navigating suggestions must not change the form"
		);
	} finally {
		frappe.call = original;
	}
});

test("the invoice action is absent after submission", () => {
	const { frm } = invoice();
	const buttons = [];
	frm.add_custom_button = (label) => buttons.push(label);
	handlers["Purchase Invoice"].refresh(frm);
	assert.equal(buttons.length, 1);
	frm.doc.docstatus = 1;
	handlers["Purchase Invoice"].refresh(frm);
	assert.equal(buttons.length, 1);
});

test("a configured AI without an AI result does not claim to have classified the item", () => {
	const { frm, row, input } = invoice();
	const wizard = new helper.AccountSuggestionDialog(frm, input, row);
	wizard.result = {
		...expense,
		ai_status: "ok",
		suggestions: [{ account: "OFFICE", reason: "Rule", source: "rule" }],
	};
	assert.doesNotMatch(wizard.result_html(), /AI helped classify/);
	wizard.result.suggestions[0].source = "ai";
	assert.match(wizard.result_html(), /AI helped classify/);
});

function suggestion_html(suggestion) {
	const { frm, row, input } = invoice();
	const wizard = new helper.AccountSuggestionDialog(frm, input, row);
	wizard.result = { ...expense, ai_status: "disabled", suggestions: [suggestion] };
	return wizard.result_html();
}

test("source-backed rules show the company account, cited reference and separate review dates", () => {
	const html = suggestion_html({
		account: "7030 - GWG - A",
		source: "rule",
		reason: "Long-term operating equipment under the cost limit.",
		rule_valid_from: "2023-01-01",
		rule_valid_to: "2027-12-31",
		evidence: [
			{
				name: "GWG",
				title: "Geringwertige Wirtschaftsgüter",
				publisher: "BMF / USP",
				url: "https://www.usp.gv.at/gwg",
				document_reference: "EStG",
				reference: "§ 13",
				source_version: "2026",
				source_date: "2026-01-01",
				reviewed_on: "2026-10-07",
				review_due_on: "2027-10-07",
				review_status: "verified",
				summary: "The source explains the GWG conditions.",
			},
		],
	});
	assert.match(html, /7030 - GWG - A/);
	assert.match(
		html,
		/href="https:\/\/www\.usp\.gv\.at\/gwg" target="_blank" rel="noopener noreferrer">Geringwertige Wirtschaftsgüter<\/a>/
	);
	assert.match(html, /BMF \/ USP · EStG · § 13/);
	assert.match(html, /Rule valid from: 2023-01-01 · Rule valid until: 2027-12-31/);
	assert.match(html, /Version: 2026 · Source date: 2026-01-01/);
	assert.match(html, /Reviewed on: 2026-10-07 · Review due on: 2027-10-07/);
	assert.match(html, /badge-success">Reviewed<\/span>/);
	assert.match(
		html,
		/The sources explain the accounting category\. The account comes from your company&#39;s chart of accounts\./
	);
	assert.doesNotMatch(html, /officially approved|government-mandated|automatically verified/i);
});

test("overdue references request a review without declaring the rule or law invalid", () => {
	const html = suggestion_html({
		account: "5000",
		source: "rule",
		reason: "Production supplies",
		evidence: [
			{
				title: "Kontenrahmen",
				url: "https://ksw.or.at/kontenrahmen",
				review_status: "review_due",
				reviewed_on: "2024-01-01",
				review_due_on: "2025-01-01",
			},
		],
	});
	assert.match(html, /badge-warning">Review due<\/span>/);
	assert.match(html, /Reviewed on: 2024-01-01/);
	assert.match(html, /Review due on: 2025-01-01/);
	assert.doesNotMatch(html, /invalid|expired|not permitted/i);
});

test("unreviewed references and a missing review date do not claim completed verification", () => {
	for (const review_status of ["unreviewed", "verified", "unexpected", undefined]) {
		const html = suggestion_html({
			account: "5000",
			source: "rule",
			reason: "Materials",
			evidence: [
				{
					title: "Reference",
					url: "https://www.wko.at/reference",
					review_status,
				},
			],
		});
		assert.match(html, /badge-secondary">Not reviewed<\/span>/);
		assert.doesNotMatch(html, /badge-success|Reviewed on:/);
	}
});

test("legacy rules, defaults and AI results do not fabricate source support", () => {
	for (const [source, message] of [
		["item", "Saved default; no reference source is recorded."],
		["company", "Saved default; no reference source is recorded."],
		["rule", "No reference source is recorded for this accounting rule."],
		["ai", "No reference source is recorded for this AI suggestion."],
		[undefined, "No reference source is recorded for this suggestion."],
	]) {
		const html = suggestion_html({
			account: "5000",
			source,
			reason: "Saved or suggested account",
		});
		assert.ok(html.includes(message));
		assert.doesNotMatch(html, />Sources<|BMF|WKO|KSW|badge-success/);
	}
	const html = suggestion_html({ account: "5000", source: "rule", evidence: [null, "bad", {}] });
	assert.match(html, /No reference source is recorded for this accounting rule/);
});

test("all source fields are escaped and unsafe source URLs remain plain text", () => {
	const payload = '<img src=x onerror="alert(1)">';
	const html = suggestion_html({
		account: payload,
		reason: payload,
		source: "rule",
		rule_valid_from: payload,
		rule_valid_to: payload,
		evidence: [
			{
				title: payload,
				publisher: payload,
				document_reference: payload,
				reference: payload,
				source_version: payload,
				source_date: payload,
				reviewed_on: payload,
				review_due_on: payload,
				url: `javascript:${payload}`,
				summary: payload,
				review_status: "verified",
			},
		],
	});
	assert.doesNotMatch(html, /<img|href="javascript:|onerror="alert/);
	assert.match(html, /&lt;img src=x onerror=&quot;alert\(1\)&quot;&gt;/);
	assert.match(html, /javascript:&lt;img/);
});

test("only absolute HTTP or HTTPS source links can be opened", () => {
	const password_only = new URL("https://trusted.invalid/page");
	password_only.password = "placeholder";
	for (const url of [
		"javascript:alert(1)",
		"data:text/html,unsafe",
		"//trusted.invalid/page",
		"/local",
		"https://reader@trusted.invalid/page",
		password_only.href,
		"https://",
		"file:///private/file",
	]) {
		const html = suggestion_html({
			account: "5000",
			source: "rule",
			evidence: [{ title: "Reference", url }],
		});
		assert.doesNotMatch(html, /href=/, url);
		assert.ok(
			html.includes(escape_html(url)),
			"An unusable source URL remains visible as plain text"
		);
	}
	for (const url of ["https://trusted.invalid/reference", "http://trusted.invalid/reference"]) {
		const html = suggestion_html({
			account: "5000",
			source: "rule",
			evidence: [{ title: "Reference", url }],
		});
		assert.ok(html.includes(`href="${url}"`));
		assert.match(html, /target="_blank" rel="noopener noreferrer"/);
	}
});

test("source and rule dates use the user's date format and retain a safe ISO fallback", () => {
	const original = frappe.datetime;
	const proposal = {
		account: "5000",
		source: "rule",
		rule_valid_from: "2023-01-01",
		rule_valid_to: "2027-12-31",
		evidence: [
			{
				title: "Reference",
				source_date: "2026-01-01",
				reviewed_on: "2026-10-07",
				review_due_on: "2027-10-07",
				review_status: "verified",
			},
		],
	};
	const formatted = [];
	try {
		frappe.datetime = {
			str_to_user(value) {
				formatted.push(value);
				return value.split("-").reverse().join(".");
			},
		};
		const html = suggestion_html(proposal);
		assert.deepEqual(formatted, [
			"2023-01-01",
			"2027-12-31",
			"2026-01-01",
			"2026-10-07",
			"2027-10-07",
		]);
		assert.match(html, /Rule valid from: 01\.01\.2023 · Rule valid until: 31\.12\.2027/);
		assert.match(html, /Source date: 01\.01\.2026/);
		assert.match(html, /Reviewed on: 07\.10\.2026 · Review due on: 07\.10\.2027/);
		frappe.datetime.str_to_user = () => {
			throw new Error("Date formatter unavailable");
		};
		assert.match(suggestion_html(proposal), /Reviewed on: 2026-10-07/);
		frappe.datetime.str_to_user = () => '<img src=x onerror="alert(1)">';
		const escaped = suggestion_html(proposal);
		assert.doesNotMatch(escaped, /<img/);
		assert.match(escaped, /&lt;img src=x onerror=&quot;alert\(1\)&quot;&gt;/);
	} finally {
		frappe.datetime = original;
	}
});

(async () => {
	for (const { name, run } of tests) {
		await run();
		console.log(`PASS ${name}`);
	}
	console.log(`${tests.length} account suggestion dialog tests passed`);
})().catch((error) => {
	console.error(error);
	process.exitCode = 1;
});
