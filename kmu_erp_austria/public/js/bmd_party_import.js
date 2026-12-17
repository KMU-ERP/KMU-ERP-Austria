(() => {
	frappe.provide("frappe.bmd_party_import");
	frappe.provide("frappe.listview_settings");
	const escape = (value) => frappe.utils.escape_html(String(value ?? ""));
	const can_import = () =>
		frappe.session.user === "Administrator" ||
		frappe.user.has_role("BMD Export Manager") ||
		frappe.user.has_role("System Manager");

	frappe.bmd_party_import.open = (defaults = {}, refresh = () => {}) => {
		let dialog;
		let preview = null;
		let running = false;
		const invalidate = () => {
			if (!dialog) return;
			preview = null;
			dialog.fields_dict.preview.$wrapper.empty();
			dialog.set_primary_action(__("Preview Import"), preview_import);
			dialog.get_primary_btn().prop("disabled", running);
		};
		const args = () => {
			const values = dialog.get_values();
			if (!values) return null;
			return {
				company: values.company,
				party_type: values.party_type,
				source: values.source,
				file_url: values.file_url,
				party_group: values.party_group,
				territory: values.territory,
				create_missing:
					values.source === "BMD File" ? Number(values.create_missing || 0) : 0,
			};
		};
		const render_preview = (result) => {
			const rows = result.rows
				.map(
					(row) => `<tr class="${row.status === "Invalid" ? "text-danger" : ""}">
					<td>${escape(row.row)}</td><td>${escape(row.account_number)}</td>
					<td>${escape(row.party_name)}</td><td>${escape(
						row.party || (row.create_party ? __("Will be created") : "")
					)}</td>
					<td>${escape(__(row.status))}</td><td>${escape(
						[
							row.address?.address_line1,
							row.address?.address_line2,
							[row.address?.pincode, row.address?.city].filter(Boolean).join(" "),
							row.address?.country ? __(row.address.country) : "",
						]
							.filter(Boolean)
							.join(", ")
					)}${
						row.address_status
							? `<br><small>${escape(
									__(
										row.address_status === "New"
											? "Address will be created"
											: "Address already exists"
									)
							  )}</small>`
							: ""
					}</td><td>${escape(row.error)}</td></tr>`
				)
				.join("");
			dialog.fields_dict.preview.$wrapper.html(`
				<p>${escape(
					__("New mappings: {0}. Existing mappings: {1}. Invalid rows: {2}.", [
						result.new,
						result.existing,
						result.invalid,
					])
				)}</p>
				<p>${escape(
					__("New addresses: {0}. Existing addresses: {1}.", [
						result.new_addresses,
						result.existing_addresses,
					])
				)}</p>
				<p>${escape(
					__("Account range: {0}–{1}. Counter after import: {2} (currently {3}).", [
						result.start,
						result.end,
						result.proposed_counter,
						result.current_counter,
					])
				)}</p>
				<div class="table-responsive" style="max-height: 45vh; overflow: auto;">
					<table class="table table-bordered table-sm"><thead><tr>
						<th>${escape(__("Row"))}</th><th>${escape(__("BMD Person Account"))}</th>
						<th>${escape(__("Name"))}</th><th>${escape(__("ERPNext Party"))}</th>
						<th>${escape(__("Status"))}</th><th>${escape(__("Address"))}</th><th>${escape(__("Error"))}</th>
					</tr></thead><tbody>${rows}</tbody></table>
				</div>`);
		};
		function update_import_action() {
			if (!dialog || !preview) return;
			const result = preview.result;
			const skip = Boolean(dialog.get_value("skip_invalid"));
			dialog.set_primary_action(
				__(result.invalid && skip ? "Import Valid Rows" : "Import Parties"),
				apply_import
			);
			dialog
				.get_primary_btn()
				.prop(
					"disabled",
					running || result.total === result.invalid || (result.invalid > 0 && !skip)
				);
		}
		async function preview_import() {
			if (running) return;
			const values = args();
			if (!values) return;
			if (values.source === "BMD File" && !values.file_url) {
				frappe.msgprint(__("Select a party import file first."));
				return;
			}
			running = true;
			dialog.get_primary_btn().prop("disabled", true);
			try {
				const response = await frappe.call({
					method: "kmu_erp_austria.bmd_export.api.preview_party_import",
					type: "POST",
					args: {
						company: values.company,
						party_type: values.party_type,
						source: values.source,
						file_url: values.file_url,
						create_missing: values.create_missing,
					},
					freeze: true,
				});
				preview = { result: response.message, args: values };
				render_preview(response.message);
			} catch {
				preview = null;
			} finally {
				running = false;
				if (preview) update_import_action();
				else dialog.get_primary_btn().prop("disabled", false);
			}
		}
		async function apply_import() {
			if (running || !preview || preview.result.total === preview.result.invalid) return;
			const skip_invalid = Number(dialog.get_value("skip_invalid") || 0);
			if (preview.result.invalid && !skip_invalid) return;
			running = true;
			dialog.get_primary_btn().prop("disabled", true);
			try {
				const response = await frappe.call({
					method: "kmu_erp_austria.bmd_export.api.import_party_accounts",
					type: "POST",
					args: { ...preview.args, skip_invalid },
					freeze: true,
				});
				dialog.hide();
				refresh();
				const result = response.message;
				frappe.msgprint({
					title: __("Party Import Complete"),
					indicator: result.skipped ? "orange" : "green",
					message: `<p>${escape(
						__(
							"Created mappings: {0}. Existing mappings: {1}. New ERPNext parties: {2}. Current counter: {3}. New addresses: {4}.",
							[
								result.created,
								result.existing,
								result.parties_created,
								result.counter,
								result.addresses_created,
							]
						)
					)}</p>
						<p>${escape(__("Processed rows: {0}. Skipped rows: {1}.", [result.imported, result.skipped]))}</p>
						${
							result.skipped
								? `<h5>${escape(
										__("Skipped rows — correct and import again")
								  )}</h5><ul>${result.skipped_rows
										.map(
											(row) =>
												`<li>${escape(
													__("Row {0}: {1} — {2}", [
														row.row,
														row.party_name || row.account_number,
														row.error,
													])
												)}</li>`
										)
										.join("")}</ul>`
								: ""
						}`,
				});
			} catch {
				// frappe.call displays the server's error; leave the preview available for correction.
			} finally {
				running = false;
				update_import_action();
			}
		}
		dialog = new frappe.ui.Dialog({
			title: __("Import Customers or Suppliers"),
			size: "extra-large",
			fields: [
				{
					fieldname: "company",
					fieldtype: "Link",
					options: "Company",
					label: __("Company"),
					reqd: 1,
					default: defaults.company || frappe.defaults.get_user_default("Company"),
					onchange: invalidate,
				},
				{
					fieldname: "party_type",
					fieldtype: "Select",
					label: __("Party Type"),
					options: "Customer\nSupplier",
					reqd: 1,
					default: defaults.party_type || "Supplier",
					onchange() {
						if (dialog) {
							dialog.set_df_property(
								"party_group",
								"options",
								`${dialog.get_value("party_type")} Group`
							);
							dialog.set_value("party_group", "");
						}
						invalidate();
					},
				},
				{
					fieldname: "source",
					fieldtype: "Select",
					label: __("Import Source"),
					options: "BMD File\nERPNext",
					default: "BMD File",
					reqd: 1,
					onchange: invalidate,
				},
				{
					fieldname: "instructions",
					fieldtype: "HTML",
					options: `<p class="text-muted">${escape(
						__(
							"BMD File imports account numbers from CSV/XLSX. ERPNext assigns new numbers to existing customers or suppliers without a mapping. Existing mappings are preserved. The counter is updated only when the import is applied."
						)
					)}</p>`,
				},
				{
					fieldname: "file_url",
					fieldtype: "Data",
					label: __("Import File"),
					description: __(
						"Required: konto and name or erpnext_id. Optional: uidnummer, strasse, adresszusatz, plz, ort, land, bundesland. An address requires strasse and ort; an empty land uses the company country. Account numbers must be within the configured range."
					),
					read_only: 1,
					depends_on: "eval:doc.source === 'BMD File'",
					onchange: invalidate,
				},
				{
					fieldname: "select_file",
					fieldtype: "Button",
					label: __("Select File"),
					depends_on: "eval:doc.source === 'BMD File'",
				},
				{
					fieldname: "create_missing",
					fieldtype: "Check",
					label: __("Create Missing ERPNext Parties"),
					default: 0,
					depends_on: "eval:doc.source === 'BMD File'",
					onchange: invalidate,
				},
				{
					fieldname: "party_group",
					fieldtype: "Link",
					options: `${defaults.party_type || "Supplier"} Group`,
					label: __("Customer or Supplier Group"),
					description: __(
						"Optional. If empty, the configured ERPNext default group is used. Without a default, the group remains empty."
					),
					depends_on: "eval:doc.source === 'BMD File' && doc.create_missing",
					get_query: () => ({ filters: { is_group: 0 } }),
					onchange: invalidate,
				},
				{
					fieldname: "territory",
					fieldtype: "Link",
					options: "Territory",
					label: __("Territory"),
					depends_on:
						"eval:doc.source === 'BMD File' && doc.create_missing && doc.party_type === 'Customer'",
					onchange: invalidate,
				},
				{
					fieldname: "skip_invalid",
					fieldtype: "Check",
					label: __("Skip Invalid Rows"),
					description: __(
						"Import only valid rows. Rows with incomplete addresses or other errors are skipped completely and listed in the result."
					),
					default: 0,
					depends_on: "eval:doc.source === 'BMD File'",
					onchange: update_import_action,
				},
				{ fieldname: "preview", fieldtype: "HTML" },
			],
			primary_action_label: __("Preview Import"),
			primary_action: preview_import,
		});
		dialog.fields_dict.select_file.$input.on("click", () => {
			new frappe.ui.FileUploader({
				allow_multiple: false,
				is_private: true,
				restrictions: { allowed_file_types: [".xlsx", ".csv"] },
				on_success(file) {
					dialog.set_value("file_url", file.file_url);
				},
			});
		});
		dialog.show();
	};

	const settings = frappe.listview_settings["BMD Party Mapping"] || {};
	if (!settings.__bmd_party_import_installed) {
		const previous = settings.onload;
		settings.onload = function (listview) {
			previous?.call(this, listview);
			if (!can_import()) return;
			const filters = listview.filter_area?.get() || [];
			const default_filter = (fieldname) =>
				filters.find((filter) => filter[1] === fieldname && filter[2] === "=")?.[3];
			listview.page.add_inner_button(__("Import Customers or Suppliers"), () =>
				frappe.bmd_party_import.open(
					{
						company: default_filter("company"),
						party_type: default_filter("party_type"),
					},
					() => {
						listview.last_args = null;
						listview.refresh();
					}
				)
			);
		};
		settings.__bmd_party_import_installed = true;
		frappe.listview_settings["BMD Party Mapping"] = settings;
	}
	frappe.ui.form.on("BMD Party Mapping", {
		refresh(frm) {
			if (!can_import()) return;
			frm.add_custom_button(__("Import Customers or Suppliers"), () =>
				frappe.bmd_party_import.open({
					company: frm.doc.company,
					party_type: frm.doc.party_type,
				})
			);
		},
	});
})();
