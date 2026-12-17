(() => {
	const mapping = frappe.provide("kmu_erp_austria.bmd_account_mapping");
	const escape = (value) => frappe.utils.escape_html(String(value ?? ""));

	mapping.default_company = (listview) => {
		const filters = listview.filter_area?.get() || listview.filters || [];
		const company_filter = filters.find(
			(filter) => filter[1] === "company" && filter[2] === "=" && filter[3]
		);
		return company_filter?.[3] || frappe.defaults.get_user_default("Company");
	};

	mapping.show_result = (result) => {
		const unmapped = result.unmapped || [];
		const rows = unmapped
			.map(
				(row, index) => `<tr>
					<td>${escape(row.account_number || "—")}</td>
					<td>${escape(row.account_name || row.erpnext_account)}</td>
					<td>${escape(__(row.reason || "No matching BMD account was found."))}</td>
					<td><button type="button" class="btn btn-default btn-xs" data-mapping-row="${index}">${escape(
					__(
						row.reason_code === "EXISTING_MAPPING"
							? "Review Mappings"
							: "Create Mapping"
					)
				)}</button></td>
				</tr>`
			)
			.join("");
		const dialog = new frappe.ui.Dialog({
			title: __("Automatic Account Mapping Result"),
			size: "extra-large",
			fields: [
				{
					fieldname: "company",
					fieldtype: "Link",
					options: "Company",
					label: __("Company"),
					default: result.company,
					read_only: 1,
				},
				{
					fieldname: "result",
					fieldtype: "HTML",
					options: `<p>${escape(
						__("ERPNext accounts checked: {0}", [result.total || 0])
					)}</p>
						<p>${escape(
							__("New mappings: {0}. Already mapped: {1}. Not mapped: {2}.", [
								result.created || 0,
								result.already_mapped || 0,
								unmapped.length,
							])
						)}</p>
						${
							unmapped.length
								? `<h5>${escape(__("Accounts Requiring Manual Mapping"))}</h5>
						<div class="table-responsive" style="max-height: 55vh; overflow: auto;">
							<table class="table table-bordered">
								<thead><tr>
									<th>${escape(__("Account Number"))}</th>
									<th>${escape(__("Account Name"))}</th>
									<th>${escape(__("Reason"))}</th>
									<th>${escape(__("Action"))}</th>
								</tr></thead>
								<tbody>${rows}</tbody>
							</table>
						</div>`
								: `<p class="text-success">${escape(
										__("All eligible ERPNext accounts are mapped.")
								  )}</p>`
						}`,
				},
			],
			primary_action_label: __("Close"),
			primary_action: () => dialog.hide(),
		});
		dialog.fields_dict.result.$wrapper.on("click", "[data-mapping-row]", function () {
			const row = unmapped[Number($(this).attr("data-mapping-row"))];
			if (!row) return;
			dialog.hide();
			if (row.reason_code === "EXISTING_MAPPING") {
				frappe.route_options = {
					company: result.company,
					erpnext_account: row.erpnext_account,
				};
				frappe.set_route("List", "BMD Account Mapping");
				return;
			}
			frappe.new_doc("BMD Account Mapping", {
				company: result.company,
				erpnext_account: row.erpnext_account,
				active: 1,
			});
		});
		dialog.show();
	};

	mapping.open = (listview) => {
		let running = false;
		const dialog = new frappe.ui.Dialog({
			title: __("Automatically Map Accounts"),
			fields: [
				{
					fieldname: "company",
					fieldtype: "Link",
					options: "Company",
					label: __("Company"),
					reqd: 1,
					default: mapping.default_company(listview),
				},
				{
					fieldname: "matching_info",
					fieldtype: "HTML",
					options: `<p class="text-muted">${escape(
						__(
							"Creates mappings for matching account numbers in the selected company. Leading zeros are ignored only when the match is unique. Existing mappings are preserved. Accounts without a unique match are listed for manual mapping."
						)
					)}</p>`,
				},
			],
			primary_action_label: __("Automatically Map Accounts"),
			primary_action(values) {
				if (running) return;
				running = true;
				dialog.get_primary_btn().prop("disabled", true);
				frappe.call({
					method: "kmu_erp_austria.bmd_export.api.auto_map_accounts",
					type: "POST",
					args: { company: values.company },
					freeze: true,
					freeze_message: __("Mapping accounts..."),
					callback(response) {
						if (!response.message) return;
						dialog.hide();
						listview.refresh();
						mapping.show_result(response.message);
					},
					always() {
						running = false;
						dialog.get_primary_btn().prop("disabled", false);
					},
				});
			},
		});
		dialog.show();
	};

	["BMD Account", "BMD Account Mapping"].forEach((doctype) => {
		const settings = frappe.listview_settings[doctype] || {};
		if (settings.__bmd_auto_mapping_installed) return;
		const previous_onload = settings.onload;
		settings.onload = function (listview) {
			previous_onload?.call(this, listview);
			if (
				frappe.session.user === "Administrator" ||
				frappe.user.has_role("BMD Export Manager") ||
				frappe.user.has_role("System Manager")
			) {
				listview.page.add_inner_button(__("Automatically Map Accounts"), () =>
					mapping.open(listview)
				);
			}
		};
		settings.__bmd_auto_mapping_installed = true;
		frappe.listview_settings[doctype] = settings;
	});
})();
