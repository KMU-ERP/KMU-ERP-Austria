(() => {
	const account_suggestion = frappe.provide("kmu_erp_austria.account_suggestion");
	if (account_suggestion.initialized) return;
	account_suggestion.initialized = true;
	const api = "kmu_erp_austria.bmd_export.suggestion_api.";
	const escape = (value) => frappe.utils.escape_html(String(value ?? ""));
	const number = (value) =>
		value !== null && value !== undefined && value !== "" && Number.isFinite(Number(value))
			? Number(value)
			: null;
	const saved_name = (frm) => (frm.is_new() ? null : frm.doc.name);
	const source_label = (source) =>
		({
			invoice: __("Current invoice account"),
			item: __("Item default"),
			item_draft: __("Current item account"),
			item_group: __("Item group default"),
			brand: __("Brand default"),
			company: __("Company default"),
			rule: __("Accounting rule"),
			ai: __("AI suggestion"),
		}[source] || __("No saved default"));

	function reference_url(value) {
		const raw = String(value ?? "").trim();
		if (!/^https?:\/\//i.test(raw)) return null;
		try {
			const url = new URL(raw);
			return ["http:", "https:"].includes(url.protocol) && !url.username && !url.password
				? url.href
				: null;
		} catch (_) {
			return null;
		}
	}

	function source_date(value) {
		const date = String(value ?? "");
		if (
			!/^\d{4}-\d{2}-\d{2}$/.test(date) ||
			typeof frappe.datetime?.str_to_user !== "function"
		)
			return date;
		try {
			return frappe.datetime.str_to_user(date) || date;
		} catch (_) {
			return date;
		}
	}

	function suggestion_evidence(suggestion) {
		const sources = Array.isArray(suggestion.evidence)
			? suggestion.evidence.filter(
					(source) =>
						source &&
						typeof source === "object" &&
						(source.title ||
							source.reference ||
							source.document_reference ||
							source.name ||
							source.url)
			  )
			: [];
		let html = "";
		const validity = [];
		if (suggestion.rule_valid_from)
			validity.push(
				`${escape(__("Rule valid from"))}: ${escape(
					source_date(suggestion.rule_valid_from)
				)}`
			);
		if (suggestion.rule_valid_to)
			validity.push(
				`${escape(__("Rule valid until"))}: ${escape(
					source_date(suggestion.rule_valid_to)
				)}`
			);
		if (validity.length)
			html += `<p class="text-muted small mb-1">${validity.join(" · ")}</p>`;
		if (!sources.length) {
			const message =
				suggestion.source === "rule"
					? __("No reference source is recorded for this accounting rule.")
					: suggestion.source === "ai"
					? __("No reference source is recorded for this AI suggestion.")
					: ["invoice", "item", "item_draft", "item_group", "brand", "company"].includes(
							suggestion.source
					  )
					? __("Saved default; no reference source is recorded.")
					: __("No reference source is recorded for this suggestion.");
			return html + `<p class="text-muted small mb-1">${escape(message)}</p>`;
		}
		html += `<div class="border-top mt-2 pt-2"><div class="small font-weight-bold mb-1">${escape(
			__("Sources")
		)}</div>`;
		for (const source of sources) {
			const title =
				source.title ||
				source.reference ||
				source.document_reference ||
				source.name ||
				__("Reference source");
			const url = reference_url(source.url);
			const link = url
				? `<a href="${escape(url)}" target="_blank" rel="noopener noreferrer">${escape(
						title
				  )}</a>`
				: escape(title);
			const status =
				source.review_status === "review_due"
					? [__("Review due"), "warning"]
					: source.review_status === "verified" && source.reviewed_on
					? [__("Reviewed"), "success"]
					: [__("Not reviewed"), "secondary"];
			html += `<div class="small mb-2"><div class="d-flex justify-content-between align-items-start flex-wrap"><span>${link}</span><span class="badge badge-${
				status[1]
			}">${escape(status[0])}</span></div>`;
			const references = [
				...new Set(
					[source.publisher, source.document_reference, source.reference].filter(Boolean)
				),
			];
			if (references.length)
				html += `<div class="text-muted">${references.map(escape).join(" · ")}</div>`;
			const metadata = [];
			if (source.source_version)
				metadata.push(`${escape(__("Version"))}: ${escape(__(source.source_version))}`);
			if (source.source_date)
				metadata.push(
					`${escape(__("Source date"))}: ${escape(source_date(source.source_date))}`
				);
			if (metadata.length) html += `<div class="text-muted">${metadata.join(" · ")}</div>`;
			const review = [];
			if (source.reviewed_on)
				review.push(
					`${escape(__("Reviewed on"))}: ${escape(source_date(source.reviewed_on))}`
				);
			if (source.review_due_on)
				review.push(
					`${escape(__("Review due on"))}: ${escape(source_date(source.review_due_on))}`
				);
			if (review.length) html += `<div class="text-muted">${review.join(" · ")}</div>`;
			if (!url && source.url) html += `<div class="text-muted">${escape(source.url)}</div>`;
			if (source.summary) html += `<p class="mb-0">${escape(__(source.summary))}</p>`;
			html += "</div>";
		}
		return html + "</div>";
	}

	function form_state(frm, row, company) {
		const item = row || frm.doc;
		return JSON.stringify({
			docname: saved_name(frm),
			company: row ? frm.doc.company : company,
			docstatus: frm.doc.docstatus,
			item_code: item.item_code,
			item_name: item.item_name,
			description: item.description,
			item_group: item.item_group,
			brand: item.brand,
			account: row
				? row.expense_account
				: (frm.doc.item_defaults || []).find((defaults) => defaults.company === company)
						?.expense_account,
			is_stock_item: item.is_stock_item,
			is_fixed_asset: item.is_fixed_asset,
			posting_date: frm.doc.posting_date,
			conversion_rate: frm.doc.conversion_rate,
			qty: item.qty,
			stock_qty: item.stock_qty,
			uom: item.uom,
			net_amount: item.net_amount,
			base_net_amount: item.base_net_amount,
			taxes: row ? frm.doc.taxes : undefined,
		});
	}

	function with_state(context, frm, row) {
		Object.defineProperty(context, "_form_state", {
			value: form_state(frm, row, context.company),
			enumerable: false,
		});
		return context;
	}

	function unit_costs(doc, row) {
		const qty = Math.abs(number(row.qty) ?? 0);
		const conversion = number(doc.conversion_rate);
		let net = number(row.base_net_amount);
		if (net === null && conversion !== null && number(row.net_amount) !== null)
			net = Number(row.net_amount) * conversion;
		if (!qty || net === null) return { unit_net_amount: null, unit_gross_amount: null };
		net = Math.abs(net) / qty;
		if (!(doc.taxes || []).length) return { unit_net_amount: net, unit_gross_amount: net };
		if (conversion === null) return { unit_net_amount: net, unit_gross_amount: null };
		let taxes = 0;
		const matching = (doc.items || []).filter((item) => item.item_code === row.item_code);
		const denominator = matching.reduce(
			(sum, item) => sum + Math.abs(number(item.net_amount) ?? 0),
			0
		);
		const row_net = Math.abs(number(row.net_amount) ?? 0);
		for (const tax of doc.taxes) {
			if (!(number(tax.tax_amount) ?? number(tax.base_tax_amount) ?? 0)) continue;
			let details;
			try {
				details =
					typeof tax.item_wise_tax_detail === "string"
						? JSON.parse(tax.item_wise_tax_detail)
						: tax.item_wise_tax_detail;
			} catch (_) {
				return { unit_net_amount: net, unit_gross_amount: null };
			}
			const amount = Array.isArray(details?.[row.item_code])
				? number(details[row.item_code][1])
				: null;
			if (amount === null || !denominator)
				return { unit_net_amount: net, unit_gross_amount: null };
			const sign = tax.add_deduct_tax === "Deduct" ? -1 : 1;
			taxes += (sign * Math.abs(amount) * conversion * row_net) / denominator;
		}
		return { unit_net_amount: net, unit_gross_amount: net + taxes / qty };
	}

	function purchase_context(frm, row) {
		return with_state(
			{
				doctype: "Purchase Invoice",
				docname: saved_name(frm),
				company: frm.doc.company,
				item_code: row.item_code,
				item_name: row.item_name || row.item_code,
				description: row.description,
				item_group: row.item_group,
				row_name: row.name,
				row_idx: row.idx,
				current_account: row.expense_account,
				posting_date: frm.doc.posting_date,
				is_fixed_asset: row.is_fixed_asset,
				...unit_costs(frm.doc, row),
			},
			frm,
			row
		);
	}

	function item_context(frm, company) {
		return with_state(
			{
				doctype: "Item",
				docname: saved_name(frm),
				company,
				item_code: saved_name(frm),
				item_name: frm.doc.item_name || frm.doc.item_code,
				description: frm.doc.description,
				item_group: frm.doc.item_group,
				brand: frm.doc.brand,
				current_account: (frm.doc.item_defaults || []).find(
					(row) => row.company === company
				)?.expense_account,
				is_stock_item: frm.doc.is_stock_item,
				is_fixed_asset: frm.doc.is_fixed_asset,
				unit_net_amount: null,
				unit_gross_amount: null,
			},
			frm,
			null
		);
	}

	function merge_answers(previous, values) {
		const answers = { ...previous };
		if (values.usage && values.usage !== previous.usage) {
			delete answers.long_term;
			delete answers.category;
		}
		return Object.assign(answers, values);
	}

	function question_fields(questions, answers) {
		return questions.map((question) => ({
			fieldname: question.fieldname,
			label: __(question.label),
			fieldtype: question.fieldtype === "Currency" ? "Currency" : "Select",
			options:
				question.fieldtype === "Currency"
					? undefined
					: [
							{ value: "", label: "" },
							...(question.options || []).map((option) => ({
								value: option.value,
								label: escape(__(option.label)),
							})),
					  ],
			reqd: 1,
			default: answers[question.fieldname],
			description: escape(__(question.description || "")),
		}));
	}

	async function apply_selection(frm, row, context, result, account, remember) {
		const stock_default =
			result.workflow === "stock" && result.application_target === "item_default";
		if (!result.can_apply || (result.workflow !== "expense" && !stock_default))
			throw new Error(__("Review the stock or asset workflow before changing the account."));
		if (!account) throw new Error(__("Select an expense account."));
		if (
			context._form_state !== undefined &&
			context._form_state !== form_state(frm, row, context.company)
		) {
			throw new Error(
				__(
					"The article or invoice has changed. Open the assistant again to update the suggestion."
				)
			);
		}
		if (context.doctype === "Item") {
			let defaults = (frm.doc.item_defaults || []).find(
				(item) => item.company === context.company
			);
			if (!defaults) defaults = frm.add_child("item_defaults", { company: context.company });
			await frappe.model.set_value(
				defaults.doctype,
				defaults.name,
				"expense_account",
				account
			);
			frm.dirty();
			frm.refresh_field("item_defaults");
			return {
				applied: true,
				remembered: false,
				message: __("The item default has been updated. Save the item to keep it."),
			};
		}
		if (remember && !result.can_remember)
			throw new Error(__("This account cannot be saved as an item default."));
		if (
			frm.doc.docstatus !== 0 ||
			frm.doc.company !== context.company ||
			!(frm.doc.items || []).includes(row) ||
			row.item_code !== context.item_code
		) {
			throw new Error(__("The invoice position has changed. Open the assistant again."));
		}
		if (stock_default) {
			if (!result.can_remember || !context.item_code)
				throw new Error(__("This account cannot be saved as an item default."));
			const response = await frappe.call({
				method: api + "remember_stock_consumption_account",
				type: "POST",
				args: { company: context.company, item_code: context.item_code, account },
			});
			if (!response.message?.remembered)
				throw new Error(
					__(
						"The item default could not be saved. Check your item permissions and try again from the item."
					)
				);
			return {
				applied: false,
				remembered: true,
				row_name: row.name,
				message: __(
					"The consumption account has been saved as the item default. The invoice account has not changed."
				),
			};
		}
		await frappe.model.set_value(row.doctype, row.name, "expense_account", account);
		frm.dirty();
		frm.refresh_field("items");
		if (row.expense_account !== account)
			throw new Error(
				__("ERPNext changed the selected account. Review the invoice before continuing.")
			);
		if (!remember)
			return {
				applied: true,
				remembered: false,
				row_name: row.name,
				message: __(
					"The account has been applied to this position. Save the invoice to keep it."
				),
			};
		const position = row.idx;
		await frm.save();
		if (frm.is_new() || frm.is_dirty())
			throw new Error(__("Save the invoice before saving an item default."));
		const saved =
			(frm.doc.items || []).find((item) => item.name === row.name) ||
			(frm.doc.items || []).find(
				(item) => item.idx === position && item.item_code === context.item_code
			);
		if (!saved || saved.expense_account !== account)
			throw new Error(
				__(
					"ERPNext saved a different account. No item default was changed; review the saved invoice."
				)
			);
		try {
			await frappe.call({
				method: api + "remember_account_suggestion",
				type: "POST",
				args: {
					company: context.company,
					item_code: context.item_code,
					account,
					invoice_name: frm.doc.name,
					invoice_row: saved.name,
				},
			});
			return {
				applied: true,
				remembered: true,
				row_name: saved.name,
				message: __("The invoice and the item default have been saved."),
			};
		} catch (_) {
			return {
				applied: true,
				remembered: false,
				row_name: saved.name,
				message: __(
					"The invoice was saved, but the item default could not be saved. Check your item permissions and try again from the item."
				),
			};
		}
	}

	class AccountSuggestionDialog {
		constructor(frm, context, row = null, on_done = null) {
			this.frm = frm;
			this.context = context;
			this.row = row;
			this.on_done = on_done;
			this.answers = {};
			this.history = [];
		}

		show(fields, label, action, back) {
			const previous = this.dialog;
			const dialog = new frappe.ui.Dialog({
				title: __("Account Suggestion"),
				size: "large",
				fields,
				primary_action_label: label,
				primary_action: async (values) => {
					if (this.busy) return;
					this.busy = true;
					dialog.get_primary_btn().prop("disabled", true);
					try {
						await action(values);
					} catch (error) {
						if (error instanceof Error)
							frappe.msgprint({
								title: __("Account Suggestion"),
								message: escape(error.message),
								indicator: "orange",
							});
					} finally {
						this.busy = false;
						dialog.get_primary_btn().prop("disabled", false);
					}
				},
				secondary_action_label: back ? __("Back") : __("Close"),
				secondary_action: () => {
					if (!this.busy) back ? back() : dialog.hide();
				},
			});
			this.dialog = dialog;
			this.frm.__account_suggestion_dialog = dialog;
			previous?.hide();
			dialog.show();
			return dialog;
		}

		async evaluate() {
			const response = await frappe.call({
				method: api + "get_account_suggestion",
				type: "POST",
				args: {
					context_json: JSON.stringify(this.context),
					answers_json: JSON.stringify(this.answers),
				},
			});
			this.result = response.message;
			return this.result;
		}

		async start() {
			await this.evaluate();
			this.show_context();
		}

		summary(step) {
			const result = this.result;
			let html = `<p class="text-muted">${escape(step)}</p><h5>${escape(
				result.item_name || this.context.item_name || __("Invoice position")
			)}</h5>`;
			html += `<p>${escape(__("Company"))}: ${escape(this.context.company)}</p>`;
			const stock_default =
				result.workflow === "stock" && result.application_target === "item_default";
			const account = stock_default
				? result.current_account
				: this.context.current_account || result.current_account;
			html += `<p>${escape(
				stock_default ? __("Current consumption account") : __("Current account")
			)}: <strong>${escape(
				account || __("None")
			)}</strong><br><span class="text-muted">${escape(
				source_label(result.existing_source)
			)}</span></p>`;
			if (stock_default && this.row)
				html += `<p>${escape(__("Invoice account"))}: <strong>${escape(
					result.invoice_account || this.context.current_account || __("None")
				)}</strong></p>`;
			if (
				this.context.unit_net_amount !== null &&
				this.context.unit_net_amount !== undefined
			) {
				const currency = result.currency || this.frm.doc.company_currency;
				const formatted =
					currency && typeof format_currency === "function"
						? format_currency(this.context.unit_net_amount, currency)
						: this.context.unit_net_amount;
				html += `<p>${escape(__("Net cost per unit"))}: ${escape(formatted)}</p>`;
			}
			if (result.workflow_message)
				html += `<div class="alert alert-${
					result.workflow === "asset" || (result.workflow === "stock" && !stock_default)
						? "warning"
						: "info"
				}">${escape(__(result.workflow_message))}</div>`;
			return html;
		}

		show_context() {
			const fields = [
				{
					fieldname: "context",
					fieldtype: "HTML",
					options: this.summary(__("1 of 3 · Review the article and its defaults")),
				},
			];
			if (this.result.existing_source)
				fields.push({
					fieldname: "review",
					label: __("Review the existing account and suggest alternatives"),
					fieldtype: "Check",
					default: this.answers.review ? 1 : 0,
					description: __(
						"The current account is only replaced when you confirm a selection."
					),
				});
			this.show(fields, __("Next"), async (values) => {
				this.answers.review =
					values.review === undefined
						? Boolean(this.answers.review)
						: Boolean(values.review);
				await this.evaluate();
				this.show_next();
			});
		}

		show_next() {
			if (this.result.questions?.length) this.show_questions(this.result.questions);
			else this.show_result();
		}

		back() {
			const previous = this.history.pop();
			if (!previous) return this.show_context();
			this.answers = { ...previous.answers };
			this.show_questions(previous.questions);
		}

		show_questions(questions) {
			this.show(
				[
					{
						fieldname: "context",
						fieldtype: "HTML",
						options: this.summary(__("2 of 3 · Describe the intended use")),
					},
					...question_fields(questions, this.answers),
				],
				__("Next"),
				async (values) => {
					const selected = Object.fromEntries(
						questions.map((question) => [
							question.fieldname,
							values[question.fieldname],
						])
					);
					this.answers = merge_answers(this.answers, selected);
					this.history.push({ questions, answers: { ...this.answers } });
					await this.evaluate();
					this.show_next();
				},
				() => this.back()
			);
		}

		result_html() {
			const result = this.result;
			let html = this.summary(
				result.can_apply
					? __("3 of 3 · Check the suggestion")
					: __("Review the item settings")
			);
			if (!result.can_apply) {
				return (
					html +
					`<p>${escape(
						__(
							"The assistant has not changed or saved an account. Use the button to review the relevant item settings."
						)
					)}</p>`
				);
			}
			if (result.suggestions?.length) {
				html += `<div class="list-group mb-3">${result.suggestions
					.map(
						(suggestion) =>
							`<div class="list-group-item"><div class="d-flex justify-content-between align-items-start"><strong>${escape(
								suggestion.account
							)}</strong><span class="badge badge-secondary">${escape(
								source_label(suggestion.source)
							)}</span></div><p class="mt-2 mb-1">${escape(
								__(suggestion.reason)
							)}</p>${suggestion_evidence(suggestion)}${
								result.can_apply
									? `<button type="button" class="btn btn-xs btn-default mt-1" data-account="${escape(
											suggestion.account
									  )}">${escape(__("Select this account"))}</button>`
									: ""
							}</div>`
					)
					.join("")}</div>`;
				if (
					result.suggestions.some(
						(suggestion) =>
							Array.isArray(suggestion.evidence) && suggestion.evidence.length
					)
				) {
					html += `<p class="text-muted small">${escape(
						__(
							"The sources explain the accounting category. The account comes from your company's chart of accounts."
						)
					)}</p>`;
				}
			} else {
				html += `<p>${escape(
					__(
						"No clear suggestion was found. Review the intended use or select an expense account manually."
					)
				)}</p>`;
			}
			const ai_labels = {
				disabled: __(
					"AI is disabled. Suggestions use saved defaults and accounting rules."
				),
				not_used: __("The suggestion uses saved defaults or accounting rules."),
				ok: __(
					"AI helped classify this article. Check the account and the reason before applying it."
				),
				unavailable: __(
					"AI was unavailable. Saved defaults and accounting rules remain available."
				),
			};
			const ai_status =
				result.ai_status === "ok" &&
				!result.suggestions?.some((suggestion) => suggestion.source === "ai")
					? "not_used"
					: result.ai_status;
			html += `<p class="text-muted small">${escape(
				ai_labels[ai_status] || ai_labels.not_used
			)}</p>`;
			if (result.bmd_mapping) {
				const mappings = Array.isArray(result.bmd_mapping)
					? result.bmd_mapping
					: [result.bmd_mapping];
				for (const mapping of mappings) {
					if (mapping.account_number)
						html += `<p>${escape(
							__("BMD mapping for the suggested account")
						)}: ${escape(result.suggestions?.[0]?.account || "")} → ${escape(
							mapping.account_number
						)} ${escape(mapping.account_name || "")}</p>`;
					else if (mapping.message)
						html += `<p class="text-muted">${escape(__(mapping.message))}</p>`;
				}
			}
			html += `<button type="button" class="btn btn-xs btn-default" data-open-mappings>${escape(
				__("Review BMD Account Mappings")
			)}</button>`;
			return html;
		}

		async review_item_settings(dialog) {
			const fieldname =
				this.result.workflow === "stock" ? "is_stock_item" : "is_fixed_asset";
			if (this.context.doctype === "Item") {
				dialog.hide();
				this.frm.scroll_to_field(fieldname);
			} else {
				if (!this.context.item_code)
					throw new Error(__("Choose an item before opening its settings."));
				frappe.route_options = { scroll_to: fieldname };
				await frappe.set_route("Form", "Item", this.context.item_code);
				dialog.hide();
			}
			frappe.show_alert(
				{
					message: __(
						"The item settings are shown. The assistant has not changed or saved an account."
					),
					indicator: "blue",
				},
				10
			);
		}

		show_result() {
			const result = this.result;
			const stock_default =
				result.workflow === "stock" && result.application_target === "item_default";
			const fields = [
				{ fieldname: "result", fieldtype: "HTML", options: this.result_html() },
			];
			if (result.can_apply) {
				fields.push({
					fieldname: "account",
					label: stock_default
						? __("Consumption expense account")
						: __("Expense account to apply"),
					fieldtype: "Link",
					options: "Account",
					reqd: 1,
					default: result.suggestions?.[0]?.account,
					get_query: () => ({
						filters: {
							company: this.context.company,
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
					}),
					description: stock_default
						? __(
								"Used for stock consumption and as the BMD mapping source for purchase invoice stock or goods-received clearing accounts. Save the item default and maintain its BMD account mapping. The ERPNext invoice account remains unchanged."
						  )
						: __("You can choose a different expense account for this company."),
				});
				if (this.row && result.can_remember && !stock_default)
					fields.push({
						fieldname: "remember",
						label: __("Save as the item default for this company"),
						fieldtype: "Check",
						default: 0,
						description: __(
							"This saves the invoice first, verifies its account and then updates the item default for future purchases."
						),
					});
			}
			let label = this.row ? __("Apply to this position") : __("Set the item default");
			if (stock_default)
				label = this.row
					? __("Save the item consumption account")
					: __("Set the consumption account");
			if (!result.can_apply) {
				label =
					this.context.doctype !== "Item"
						? __("Open item settings")
						: result.workflow === "stock"
						? __("Show stock settings")
						: __("Show asset settings");
			}
			const dialog = this.show(
				fields,
				label,
				async (values) => {
					if (!result.can_apply) {
						await this.review_item_settings(dialog);
						return;
					}
					const outcome = await apply_selection(
						this.frm,
						this.row,
						this.context,
						result,
						values.account,
						Boolean(values.remember)
					);
					frappe.show_alert(
						{
							message: outcome.message,
							indicator: outcome.remembered || !values.remember ? "green" : "orange",
						},
						8
					);
					dialog.hide();
					this.on_done?.(outcome);
				},
				() => this.back()
			);
			dialog.$wrapper.on("click", "[data-account]", (event) => {
				if (!this.busy)
					dialog.set_value("account", event.currentTarget.getAttribute("data-account"));
			});
			dialog.$wrapper.on("click", "[data-open-mappings]", () => {
				if (this.busy) return;
				dialog.hide();
				frappe.route_options = { company: this.context.company };
				frappe.set_route("List", "BMD Account Mapping");
			});
		}
	}

	function show_purchase_overview(frm, completed = new Map()) {
		const rows = (frm.doc.items || []).filter((row) => row.item_code);
		if (!rows.length)
			return frappe.msgprint(
				__("Add at least one item before checking account suggestions.")
			);
		const options = rows.map((row) => ({
			value: row.name,
			label: escape(`${row.idx}. ${row.item_name || row.item_code}`),
		}));
		const next = rows.find((row) => !completed.has(row.name));
		const introduction = next
			? __(
					"Choose a position to review. Accounts are applied individually after confirmation."
			  )
			: __(
					"All positions have been reviewed. Save the invoice to keep any unsaved changes."
			  );
		const table = `<p>${escape(
			introduction
		)}</p><div class="table-responsive"><table class="table table-bordered"><thead><tr><th>${escape(
			__("Item")
		)}</th><th>${escape(__("Current account"))}</th><th>${escape(
			__("Status")
		)}</th></tr></thead><tbody>${rows
			.map(
				(row) =>
					`<tr><td>${escape(row.idx)}. ${escape(
						row.item_name || row.item_code
					)}</td><td>${escape(row.expense_account || __("None"))}</td><td>${escape(
						completed.has(row.name)
							? completed.get(row.name).applied
								? __("Applied")
								: __("Item default saved")
							: __("To review")
					)}</td></tr>`
			)
			.join("")}</tbody></table></div>`;
		const fields = [{ fieldname: "overview", fieldtype: "HTML", options: table }];
		if (next)
			fields.push({
				fieldname: "position",
				label: __("Invoice position"),
				fieldtype: "Select",
				options,
				reqd: 1,
				default: next.name,
			});
		const dialog = new frappe.ui.Dialog({
			title: __("Check Account Suggestions"),
			size: "large",
			fields,
			primary_action_label: next ? __("Review this position") : __("Done"),
			async primary_action(values) {
				if (!next) {
					dialog.hide();
					return;
				}
				const row = (frm.doc.items || []).find((item) => item.name === values.position);
				if (!row) return;
				dialog.get_primary_btn().prop("disabled", true);
				try {
					const wizard = new AccountSuggestionDialog(
						frm,
						purchase_context(frm, row),
						row,
						(outcome) => {
							completed.set(outcome.row_name || row.name, outcome);
							show_purchase_overview(frm, completed);
						}
					);
					await wizard.start();
					dialog.hide();
				} finally {
					dialog.get_primary_btn().prop("disabled", false);
				}
			},
		});
		frm.__account_suggestion_dialog = dialog;
		dialog.show();
	}

	function show_item_company(frm) {
		const companies = [
			...new Set((frm.doc.item_defaults || []).map((row) => row.company).filter(Boolean)),
		];
		const preferred = frappe.defaults.get_user_default("Company");
		const start = (company) =>
			new AccountSuggestionDialog(frm, item_context(frm, company)).start();
		if (companies.length === 1) return start(companies[0]);
		const dialog = new frappe.ui.Dialog({
			title: __("Account Suggestion"),
			fields: [
				{
					fieldname: "company",
					label: __("Company"),
					fieldtype: "Link",
					options: "Company",
					reqd: 1,
					default: preferred || companies[0],
					description: __("The expense account is stored separately for each company."),
				},
			],
			primary_action_label: __("Next"),
			async primary_action(values) {
				dialog.get_primary_btn().prop("disabled", true);
				try {
					await start(values.company);
					dialog.hide();
				} finally {
					dialog.get_primary_btn().prop("disabled", false);
				}
			},
		});
		frm.__account_suggestion_dialog = dialog;
		dialog.show();
	}

	function already_open(frm) {
		if (frm.__account_suggestion_pending) return true;
		if (!frm.__account_suggestion_dialog?.display) return false;
		frm.__account_suggestion_dialog.$wrapper.trigger("focus");
		return true;
	}

	frappe.ui.form.on("Item", {
		refresh(frm) {
			if (
				frm.doc.disabled ||
				(frm.is_new() ? !frappe.model.can_create("Item") : !frappe.model.can_write("Item"))
			)
				return;
			frm.add_custom_button(__("Account Suggestion"), async () => {
				if (already_open(frm)) return;
				frm.__account_suggestion_pending = true;
				try {
					await show_item_company(frm);
				} finally {
					frm.__account_suggestion_pending = false;
				}
			});
		},
	});
	frappe.ui.form.on("Purchase Invoice", {
		refresh(frm) {
			if (
				frm.doc.docstatus !== 0 ||
				(frm.is_new()
					? !frappe.model.can_create("Purchase Invoice")
					: !frappe.model.can_write("Purchase Invoice"))
			)
				return;
			frm.add_custom_button(__("Check Account Suggestions"), () => {
				if (already_open(frm)) return;
				if (!frm.doc.company)
					return frappe.msgprint(
						__("Select a company before checking account suggestions.")
					);
				show_purchase_overview(frm);
			});
		},
	});

	Object.assign(account_suggestion, {
		unit_costs,
		purchase_context,
		item_context,
		merge_answers,
		question_fields,
		apply_selection,
		AccountSuggestionDialog,
	});
})();
