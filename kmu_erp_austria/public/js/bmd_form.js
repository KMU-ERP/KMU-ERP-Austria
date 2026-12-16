const bmd_form_doctypes = [
	"BMD Account",
	"BMD Account Mapping",
	"BMD Dimension Mapping",
	"BMD Export Batch",
	"BMD Export Batch Item",
	"BMD Export Profile",
	"BMD Export Settings",
	"BMD Module Settings",
	"BMD Party Mapping",
	"BMD Tax Mapping",
	"BMD Tax Code",
	"Account Suggestion Rule",
];

function apply_bmd_form_style(frm) {
	if (!frm.page?.wrapper) return;
	frm.page.wrapper.addClass("bmd-modern-form");
	frm.page.wrapper.attr("data-bmd-doctype", frappe.scrub(frm.doctype));

	if (!frm.__bmd_help_menu_added) {
		frm.page.add_menu_item(__("BMD Export Help"), () => frappe.set_route("bmd-export-help"));
		frm.__bmd_help_menu_added = true;
	}
}

bmd_form_doctypes.forEach((doctype) => {
	frappe.ui.form.on(doctype, {
		setup(frm) {
			apply_bmd_form_style(frm);
			if (doctype === "Account Suggestion Rule") {
				frm.set_query("account", () => ({
					filters: {
						company: frm.doc.company || "",
						root_type: "Expense",
						report_type: "Profit and Loss",
						is_group: 0,
						disabled: 0,
						account_type: [
							"not in",
							[
								"Tax",
								"Stock",
								"Stock Adjustment",
								"Stock Received But Not Billed",
								"Expenses Included In Valuation",
								"Expenses Included In Asset Valuation",
							],
						],
					},
				}));
			}
			if (doctype === "BMD Account Mapping") {
				frm.set_query("erpnext_account", () => ({
					filters: { company: frm.doc.company || "", is_group: 0, disabled: 0 },
				}));
				frm.set_query("bmd_account", () => ({
					filters: { company: frm.doc.company || "", active: 1 },
				}));
				const account_field = frm.fields_dict.bmd_account;
				if (!account_field.__bmd_number_labels) {
					const merge_duplicates = account_field.merge_duplicates.bind(account_field);
					account_field.merge_duplicates = (results) =>
						merge_duplicates(results).map((item) => {
							if (item.action || !item.value || !item.description) return item;
							const prefix = `${item.value}, `;
							const description =
								item.description === item.value
									? ""
									: item.description.startsWith(prefix)
									? item.description.slice(prefix.length)
									: item.description;
							return { ...item, description };
						});
					account_field.__bmd_number_labels = true;
				}
			}
		},
		company(frm) {
			if (doctype === "Account Suggestion Rule") {
				const field = frm.fields_dict.account;
				if (field.$input) field.$input.cache = {};
				if (field.awesomplete) field.awesomplete.list = [];
				return;
			}
			if (doctype !== "BMD Account Mapping") return;
			["erpnext_account", "bmd_account"].forEach((fieldname) => {
				const field = frm.fields_dict[fieldname];
				if (field.$input) field.$input.cache = {};
				if (field.awesomplete) field.awesomplete.list = [];
			});
		},
		refresh(frm) {
			apply_bmd_form_style(frm);
			frappe.bmd_mapping_help?.attach(frm);
			if (doctype === "BMD Tax Mapping") {
				frm.add_custom_button(__("Manage BMD Tax Codes"), () =>
					frappe.set_route("List", "BMD Tax Code")
				);
			}
		},
	});
});
