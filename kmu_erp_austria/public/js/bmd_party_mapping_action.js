(() => {
	for (const party_type of ["Customer", "Supplier"]) {
		frappe.ui.form.on(party_type, {
			refresh(frm) {
				if (!frappe.model.can_create("BMD Party Mapping") || frm.doc.disabled) return;
				frm.add_custom_button(
					__("Create BMD Mapping"),
					async () => {
						if (frm.__bmd_mapping_busy) return;
						frm.__bmd_mapping_busy = true;
						try {
							if (frm.is_new() || frm.is_dirty()) await frm.save();
							if (frm.is_new() || frm.is_dirty()) return;
							const response = await frappe.call({
								method: "frappe.client.get_list",
								args: {
									doctype: "BMD Export Settings",
									fields: ["company"],
									limit_page_length: 0,
								},
							});
							const companies = response.message.map((row) => row.company);
							if (!companies.length) {
								frappe.msgprint(
									__(
										"Create BMD Export Settings for your company before creating a party mapping."
									)
								);
								return;
							}
							const create = async (company) => {
								const result = (
									await frappe.call({
										method: "kmu_erp_austria.bmd_export.api.create_party_mapping",
										type: "POST",
										args: { company, party_type, party: frm.doc.name },
										freeze: true,
									})
								).message;
								if (result.multiple) {
									frappe.route_options = {
										company,
										party_type,
										party: frm.doc.name,
									};
									await frappe.set_route("List", "BMD Party Mapping");
								} else {
									frappe.show_alert({
										message: __(
											result.existing
												? "Existing BMD mapping opened."
												: "BMD mapping created with account {0}.",
											[result.account_number]
										),
										indicator: "green",
									});
									await frappe.set_route(
										"Form",
										"BMD Party Mapping",
										result.name
									);
								}
							};
							if (companies.length === 1) {
								await create(companies[0]);
							} else {
								const preferred = frappe.defaults.get_user_default("Company");
								const dialog = new frappe.ui.Dialog({
									title: __("Create BMD Mapping"),
									fields: [
										{
											fieldname: "company",
											label: __("Company"),
											fieldtype: "Select",
											options: companies.join("\n"),
											reqd: 1,
											default: companies.includes(preferred)
												? preferred
												: companies[0],
										},
									],
									primary_action_label: __("Create BMD Mapping"),
									async primary_action(values) {
										dialog.get_primary_btn().prop("disabled", true);
										try {
											await create(values.company);
											dialog.hide();
										} finally {
											dialog.get_primary_btn().prop("disabled", false);
										}
									},
								});
								dialog.show();
							}
						} finally {
							frm.__bmd_mapping_busy = false;
						}
					},
					__("Create")
				);
			},
		});
	}
})();
