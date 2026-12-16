(() => {
	frappe.provide("frappe.bmd_export");

	function render_bmd_export_errors(doc) {
		const escape = (value) => frappe.utils.escape_html(String(value ?? ""));
		const fallback = doc.error_message || __("Check Validation Log for details.");
		let errors;
		try {
			errors = JSON.parse(doc.validation_log || "[]");
		} catch {
			errors = [];
		}
		if (!Array.isArray(errors) || !errors.length) errors = [{ message: fallback }];
		const tasks = new Map();
		const invoice_fields = new Set([
			"voucher_type",
			"voucher_name",
			"invoice_type",
			"invoice_name",
		]);
		for (const entry of errors) {
			const error =
				entry && typeof entry === "object" && !Array.isArray(entry)
					? entry
					: { message: entry || fallback };
			const context =
				error.context && typeof error.context === "object" && !Array.isArray(error.context)
					? Object.fromEntries(
							Object.entries(error.context).filter(
								([key]) => !invoice_fields.has(key)
							)
					  )
					: {};
			const key = bmd_export_error_key({
				code: error.code || "",
				message: error.message || fallback,
				context,
			});
			if (!tasks.has(key)) {
				tasks.set(key, {
					...error,
					message: error.message || fallback,
					context,
					invoices: new Map(),
				});
			}
			if (
				typeof error.voucher_type === "string" &&
				error.voucher_type &&
				error.voucher_name
			) {
				const invoice_key = JSON.stringify([error.voucher_type, error.voucher_name]);
				tasks.get(key).invoices.set(invoice_key, {
					doctype: error.voucher_type,
					name: error.voucher_name,
				});
			}
		}

		const context_labels = {
			party_type: __("Party Type"),
			party: __("Party"),
			erpnext_account: __("ERPNext Account"),
			invoice_account: __("ERPNext Invoice Account"),
			item_code: __("Item"),
			account_source: __("Account Source"),
			erp_tax_account: __("ERPNext Tax Account"),
			rate: __("Tax Rate"),
			tax_category: __("Tax Category"),
			country: __("Country"),
			item_group: __("Item Group"),
			transaction_type: __("Transaction Type"),
			source_type: __("Source Type"),
			source_field: __("Accounting Dimension Field"),
			source_value: __("ERPNext Value"),
			target: __("BMD Target Field"),
			mappings: __("Mappings"),
			mapping: __("Tax Mapping"),
			country_group: __("Country Group"),
			cost_center: __("Cost Center"),
			project: __("Project"),
			item_row: __("Invoice Item"),
			exported_components: __("Exported Tax Components"),
			component_count: __("Tax Components"),
			print_format: __("Print Format"),
			image: __("Image"),
			item_tax_template: __("Item Tax Template"),
			unmatched_tax_accounts: __("Tax Accounts Missing from Invoice"),
		};
		const setup_tasks = [];
		const validation_errors = [];
		for (const error of tasks.values()) {
			const context = error.context;
			const code = error.code ? ` <code>${escape(error.code)}</code>` : "";
			const context_values = Object.entries(context)
				.filter(([, value]) => value !== null && value !== undefined && value !== "")
				.map(([key, value]) => {
					const label =
						key === "party" && ["Customer", "Supplier"].includes(context.party_type)
							? __(context.party_type)
							: key === "erpnext_account" && context.invoice_account
							? __("Export Mapping Account")
							: Object.hasOwn(context_labels, key)
							? context_labels[key]
							: key;
					const display_value =
						typeof value === "object" ? JSON.stringify(value) : __(String(value));
					return `${escape(label)}: ${escape(display_value)}`;
				})
				.join(" · ");
			const mapping = bmd_export_mapping_link(error);
			const mapping_link = mapping
				? `<div><a href="${escape(mapping.path)}">${escape(__(mapping.label))}</a></div>`
				: "";
			const invoices = Array.from(error.invoices.values())
				.map(
					(invoice) =>
						`<a href="${escape(
							frappe.utils.get_form_link(invoice.doctype, invoice.name)
						)}">${escape(invoice.name)}</a>`
				)
				.join(", ");
			const invoice_links = invoices
				? `<div>${escape(__("Affected invoices"))}: ${invoices}</div>`
				: "";
			const detail = `<li class="mb-3"><strong>${escape(error.message)}</strong>${code}
				${context_values ? `<div>${context_values}</div>` : ""}${mapping_link}${invoice_links}</li>`;
			(mapping ? setup_tasks : validation_errors).push(detail);
		}
		const title =
			doc.status === "Failed"
				? __("The export failed.")
				: setup_tasks.length && doc.status === "Invalid"
				? __("Required setup before export")
				: __("The export is blocked by validation errors.");
		const setup_list = setup_tasks.length
			? `<ol class="mb-0">${setup_tasks.join("")}</ol>`
			: "";
		const errors_list = validation_errors.length
			? `${
					setup_tasks.length
						? `<strong>${escape(__("Other validation errors"))}</strong>`
						: ""
			  }
				<ul class="mb-0">${validation_errors.join("")}</ul>`
			: "";
		return `<div><strong>${escape(title)}</strong>
			<p>${escape(__("Correct the errors below, then choose Refresh Preview."))}</p>
			${setup_list}${errors_list}</div>`;
	}

	function bmd_export_error_key(value) {
		if (Array.isArray(value)) return `[${value.map(bmd_export_error_key).join(",")}]`;
		if (value && typeof value === "object") {
			return `{${Object.keys(value)
				.sort()
				.map((key) => `${JSON.stringify(key)}:${bmd_export_error_key(value[key])}`)
				.join(",")}}`;
		}
		return JSON.stringify(value);
	}

	function bmd_export_mapping_link(error) {
		if (
			["STOCK_ITEM_ACCOUNT_REQUIRED", "INVALID_STOCK_ITEM_ACCOUNT"].includes(error.code) &&
			error.context.item_code
		) {
			return {
				path: frappe.utils.get_form_link("Item", error.context.item_code),
				label: "Review Item Account Default",
			};
		}
		if (
			![
				"MISSING_MAPPING",
				"AMBIGUOUS_MAPPING",
				"INVALID_MAPPING",
				"AMBIGUOUS_DIMENSION",
				"INVALID_TAX_MAPPING",
			].includes(error.code)
		) {
			return null;
		}
		const context = error.context;
		if (context.party_type || context.party) {
			return { path: "/desk/bmd-party-mapping", label: "Party Mappings" };
		}
		if (context.erpnext_account || error.code === "INVALID_MAPPING") {
			return { path: "/desk/bmd-account-mapping", label: "Account Mappings" };
		}
		if (
			context.transaction_type ||
			context.erp_tax_account ||
			Object.hasOwn(context, "rate")
		) {
			return { path: "/desk/bmd-tax-mapping", label: "Tax Mappings" };
		}
		if (
			context.source_type ||
			context.source_field ||
			context.target ||
			error.code === "AMBIGUOUS_DIMENSION"
		) {
			return { path: "/desk/bmd-dimension-mapping", label: "Dimension Mappings" };
		}
		return null;
	}

	frappe.bmd_export.render_errors = render_bmd_export_errors;
	frappe.bmd_export.error_key = bmd_export_error_key;
	frappe.bmd_export.mapping_link = bmd_export_mapping_link;
})();
