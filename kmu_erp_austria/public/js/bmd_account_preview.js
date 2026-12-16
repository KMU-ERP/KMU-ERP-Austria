(() => {
	frappe.provide("frappe.bmd_export");

	const escape = (value) => frappe.utils.escape_html(String(value ?? ""));
	const form_link = (doctype, name) =>
		name
			? `<a href="${escape(frappe.utils.get_form_link(doctype, name))}">${escape(name)}</a>`
			: "";

	function render_account_preview(doc) {
		let entries;
		try {
			entries = JSON.parse(doc.account_preview_json || "[]");
		} catch {
			entries = [];
		}
		let rows = Array.isArray(entries)
			? entries.filter(
					(entry) => entry && typeof entry === "object" && !Array.isArray(entry)
			  )
			: [];
		if (doc.doctype === "BMD Export Batch") {
			rows = rows.filter(
				(row) => row.bmd_source_account && row.bmd_source_account !== row.erpnext_account
			);
		}
		if (!rows.length) return "";
		const has_item_account = rows.some(
			(row) => row.bmd_source_account && row.bmd_source_account !== row.erpnext_account
		);
		const explanation = has_item_account
			? `<p>${escape(
					__(
						"For these stock items, the BMD export uses the item account default. ERPNext invoice postings remain unchanged."
					)
			  )}</p>`
			: "";
		const body = rows
			.map((row) => {
				const voucher_type = row.voucher_type || doc.voucher_type;
				const voucher_name = row.voucher_name || doc.voucher_name;
				const invoice = ["Sales Invoice", "Purchase Invoice"].includes(voucher_type)
					? form_link(voucher_type, voucher_name)
					: escape(voucher_name);
				const item = row.item_code
					? form_link("Item", row.item_code)
					: escape(row.item_row);
				const source_account = row.bmd_source_account || row.erpnext_account;
				const source_label = row.source_reason
					? `<br><small class="text-muted">${escape(__(row.source_reason))}</small>`
					: "";
				return `<tr><td>${invoice}</td><td>${item}</td>
				<td>${form_link("Account", row.erpnext_account)}</td>
				<td>${form_link("Account", source_account)}${source_label}</td>
				<td>${escape(row.bmd_account)}</td></tr>`;
			})
			.join("");
		return `${explanation}<div class="table-responsive" style="max-height: 45vh; overflow: auto;">
			<table class="table table-bordered table-sm"><thead><tr>
				<th>${escape(__("Invoice"))}</th><th>${escape(__("Invoice Item"))}</th>
				<th>${escape(__("ERPNext Invoice Account"))}</th>
				<th>${escape(__("Export Mapping Account"))}</th>
				<th>${escape(__("BMD Export Account"))}</th>
			</tr></thead><tbody>${body}</tbody></table></div>`;
	}

	frappe.bmd_export.render_account_preview = render_account_preview;
	for (const doctype of ["BMD Export Batch", "BMD Export Batch Item"]) {
		frappe.ui.form.on(doctype, {
			refresh(frm) {
				frm.fields_dict.account_preview?.$wrapper.html(render_account_preview(frm.doc));
			},
		});
	}
})();
