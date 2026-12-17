frappe.pages["bmd-export-help"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: __("BMD Export Help"),
		single_column: true,
	});

	page.set_primary_action(__("Open Export Assistant"), () =>
		frappe.set_route("bmd-export-assistant")
	);
	page.add_menu_item(__("BMD Export Settings"), () =>
		frappe.set_route("List", "BMD Export Settings")
	);
	if (frappe.user_roles.includes("System Manager")) {
		page.add_menu_item(__("BMD Module Settings"), () =>
			frappe.set_route("Form", "BMD Module Settings")
		);
	}
	page.add_menu_item(__("Missing Mappings"), () =>
		frappe.set_route("query-report", "BMD Missing Mappings")
	);

	const chapters = [
		["overview", __("Overview")],
		["setup", __("Initial Setup")],
		["mappings", __("Mappings")],
		["mapping-accounts", __("Account Mappings")],
		["mapping-parties", __("Party Mappings")],
		["mapping-taxes", __("Tax Mappings")],
		["mapping-dimensions", __("Dimension Mappings")],
		["filenames", __("Attachment Filenames")],
		["export", __("Run Export")],
		["bmd-import", __("Import into BMD")],
		["errors", __("Troubleshooting")],
	];

	const content = $(
		`<div class="bmd-help">
			<nav class="bmd-help-nav frappe-card" aria-label="${__("BMD Help Chapters")}">
				<div class="bmd-help-nav-title">${__("Chapters")}</div>
				<div class="bmd-help-nav-links"></div>
			</nav>
			<main class="bmd-help-content">
				<section id="overview" class="frappe-card">
					<h2>${__("Overview")}</h2>
					<p>${__(
						"The BMD Export module creates a BMD-compatible buchungen.csv from submitted Sales and Purchase Invoices. A flat ZIP contains the CSV and all referenced documents."
					)}</p>
					<div class="alert alert-info">${__(
						"The ZIP is a transport package. Unzip it before importing and select only buchungen.csv in BMD NTCS."
					)}</div>
					<p>${__(
						"System Manager can show or hide BMD Export on the Desk for all users in BMD Module Settings. The setting remains available through search when the module is hidden. Reload the Desk after changes."
					)}</p>
					<p>${__(
						"The standard CSV profile uses a semicolon delimiter and a decimal comma, for example 3,98 for a tax amount. Create a new preview and export to use this format; completed files and custom profiles retain their original format."
					)}</p>
				</section>
				<section id="setup" class="frappe-card">
					<h2>${__("Initial Setup")}</h2>
					<p>${__(
						"Follow steps 1 to 13 for the first export. Open BMD Export Help from the BMD Export workspace, the assistant or a settings form to return to this guide."
					)}</p>
					<ol>
						<li>
							<h3>${__("Check access and prerequisites")}</h3>
							<p>${__(
								"The app must be installed and the BMD Export workspace must be available. A system administrator assigns roles in the User form: BMD Export Manager can maintain settings, import accounts and create mappings; BMD Export User can run previews and exports using the existing configuration. Background jobs must be running so the export files can be generated."
							)}</p>
							<p>${__(
								"System Manager can perform the setup, but also needs BMD Export User or BMD Export Manager to run an export. Administrator is exempt from this role check."
							)}</p>
							<p>${__(
								"Grant access to the selected Company, the Sales and Purchase Invoices to be exported and their attached files. Check Company restrictions in User Permissions as well as the user's accounting permissions. The export role does not replace these permissions."
							)}</p>
							<div class="bmd-help-actions">
								<button class="btn btn-default" data-route="List/User">${__("Open Users")}</button>
								<button class="btn btn-default" data-route="List/User Permission">${__(
									"Open User Permissions"
								)}</button>
							</div>
						</li>
						<li>
							<h3>${__("Collect the target BMD data")}</h3>
							<p>${__(
								"Ask the accountant or BMD administrator for the chart of accounts for this company, the customer and supplier account numbers, and the confirmed tax treatment for every case used on your invoices. Also confirm the NTCS CSV format, AR/ER booking symbols and any required cost-center, project, branch or OSS values."
							)}</p>
							<p>${__(
								"The mapping examples use ERPNext account names from the supplied Austrian standard chart. BMD target accounts, person accounts and dimensions are illustrative; use the values agreed for your company. Tax codes depend on your BMD setup."
							)}</p>
						</li>
						<li>
							<h3>${__("Create the company settings")}</h3>
							<p>${__(
								"Open BMD Export Settings, select New and create exactly one record for the ERPNext Company. Enable it and select the active BMD NTCS Standard profile as a starting point, then save the record. BMD Company Number is optional information; it does not select a target accounting database or BMD Cloud connection."
							)}</p>
							<div class="bmd-help-table-wrapper">
								<table class="table table-bordered bmd-help-table">
									<thead><tr><th>${__("Setting")}</th><th>${__("Starting value and purpose")}</th></tr></thead>
									<tbody>
										<tr><td>${__("CSV Filename")}</td><td><code>buchungen.csv</code></td></tr>
										<tr><td>${__("Include Booking Date")}</td><td>${__(
			"Enabled: use the invoice posting date."
		)}</td></tr>
										<tr><td>${__("Purchase Invoice BMD Voucher Number")}</td><td>${__(
			"ERPNext Name keeps the internal invoice ID. Select Supplier Invoice Number only when agreed with the accountant; every selected Purchase Invoice must then contain that number."
		)}</td></tr>
										<tr><td>${__("Use Satzart 1 KORE Allocations")} / ${__(
			"Include Foreign Exchange Rate"
		)}</td><td>${__(
			"Disabled initially. Enable only if the target BMD import requires separate KORE allocation rows or an explicit foreign exchange rate."
		)}</td></tr>
										<tr><td>${__("Default BMD Cost Center")} / ${__("Default BMD Branch")}</td><td>${__(
			"Leave empty until the target values have been confirmed. A default cost center does not replace a mapping for a populated ERPNext dimension."
		)}</td></tr>
										<tr><td>${__("Require Purchase Invoice Attachment")} / ${__(
			"Require Sales Invoice Attachment"
		)}</td><td>${__(
			"Purchase attachments are required by default; sales attachments are optional by default. Enable the sales requirement if every outgoing invoice must have a document in BMD."
		)}</td></tr>
										<tr><td>${__("Generate Sales Invoice PDF if Missing")} / ${__(
			"Sales Invoice Print Format"
		)}</td><td>${__(
			"PDF generation is disabled by default. Enable it if a Sales Invoice without an attachment should use its print view, and select the agreed print format. Test that the PDF can be generated."
		)}</td></tr>
										<tr><td>${__("Allowed Extensions")} / ${__("Allowed MIME Types")} / ${__(
			"Maximum File Size (MB)"
		)}</td><td><code>pdf,jpg,jpeg,png</code>; <code>application/pdf,image/jpeg,image/png</code>; ${__(
			"25 MB per file. The file content must match its extension."
		)}</td></tr>
										<tr><td>${__(
											"Sales Invoice Document Filename Template"
										)}</td><td><code>{{ voucher_type_code }}-{{ voucher_name }}_{{ attachment_no }}</code></td></tr>
										<tr><td>${__(
											"Purchase Invoice Document Filename Template"
										)}</td><td><code>ER-{{ bill_no or voucher_name }}-{{ party_name }}_{{ attachment_no }}</code><br>${__(
			"Leave empty to use the Sales Invoice template."
		)}</td></tr>
										<tr><td>${__("Maximum Satzart 0 Rows")} / ${__("Artifact Retention (Days)")}</td><td>${__(
			"20,000 booking rows and 365 days by default. Use a shorter export period if the booking-row limit is exceeded."
		)}</td></tr>
									</tbody>
								</table>
							</div>
							<p>${__(
								"BMD NTCS Standard uses a semicolon, UTF-8 with BOM, a decimal comma and dates in DD.MM.YYYY format. Confirm that the NTCS import uses these settings. If another format is required, open Export Profiles and create a new profile with a unique Profile Name. Copy the format values and ordered Columns from BMD NTCS Standard into the new record, keep all required columns and text as the last column, enable Active and leave Standard Profile at its default disabled value. Save the new profile and select it in the company settings."
							)}</p>
							<div class="bmd-help-actions">
								<button class="btn btn-default" data-route="List/BMD Export Settings">${__(
									"Open Settings"
								)}</button>
								<button class="btn btn-default" data-route="List/BMD Export Profile">${__(
									"Open Export Profiles"
								)}</button>
							</div>
						</li>
						<li>
							<h3>${__("Import the BMD chart of accounts")}</h3>
							<p>${__(
								"Open BMD Accounts and choose Import XLSX/CSV. Select the same Company as in the settings, optionally enter a Source such as the account-master filename, and select Select File and Preview."
							)}</p>
							<p>${__(
								"The file must have a header row and an account-number column plus an account-name column. XLSX uses the active worksheet. CSV must be UTF-8, optionally with BOM, and use a semicolon, comma or tab as delimiter. Additional columns are ignored by this importer."
							)}</p>
							<div class="bmd-help-table-wrapper">
								<table class="table table-bordered bmd-help-table">
									<thead><tr><th>${__("Column")}</th><th>${__("Accepted headers")}</th></tr></thead>
									<tbody>
										<tr><td>${__(
											"BMD Account Number"
										)}</td><td><code>kto-nr</code>, <code>konto</code>, <code>kontonummer</code>, <code>account number</code>, <code>account_number</code></td></tr>
										<tr><td>${__(
											"Account Name"
										)}</td><td><code>bezeichnung</code>, <code>kontobezeichnung</code>, <code>account name</code>, <code>account_name</code></td></tr>
									</tbody>
								</table>
							</div>
							<p>${__(
								"The accepted headers are technical column names. Copy one of the listed names exactly into the source file."
							)}</p>
							<p>${__("Example CSV with fictitious accounts:")}</p>
							<pre><code>konto;bezeichnung
4000;${__("Demo Sales")}
5000;${__("Demo Purchases")}</code></pre>
							<p>${__(
								"Account numbers must contain 1 to 10 digits; preserve leading zeros as text. Account names must be filled and account numbers must not be duplicated in the file. The confirmation shows the number of rows and invalid rows. Correct the source file if any row is invalid, then preview it again; invalid rows prevent the whole import."
							)}</p>
							<p>${__(
								"Confirm a valid preview to create the new active BMD accounts. Existing account numbers for this Company are skipped; their names are not updated. Review the imported accounts in the list before creating account mappings. Customer and supplier person accounts are entered separately in Party Mappings."
							)}</p>
							<button class="btn btn-default" data-route="List/BMD Account">${__("Open BMD Accounts")}</button>
						</li>
					</ol>
				</section>
				<section id="mappings" class="frappe-card">
					<h2>${__("Mappings")}</h2>
					${frappe.bmd_mapping_help.render()}
				</section>
				<section id="filenames" class="frappe-card">
					<h2>${__("Attachment Filenames")}</h2>
					<p>${__(
						"BMD Export Settings provides separate filename templates for Sales Invoice and Purchase Invoice attachments. Generated sales PDFs use the Sales Invoice template. An empty Purchase Invoice template uses the Sales Invoice template. The original file extension is appended automatically; only the export copy is renamed."
					)}</p>
					<pre><code>{{ invoice_number }}-{{ party_name }}</code></pre>
					<p>${__(
						"Example: test.pdf becomes AR-2026-0042-ExampleCustomer.pdf. The verified source extension is appended automatically."
					)}</p>
					<pre><code>ER-{{ bill_no or voucher_name }}-{{ party_name }}_{{ attachment_no }}</code></pre>
					<p>${__(
						"Purchase example: ER-2026-0042-ExampleSupplier_1.pdf. bill_no uses the supplier invoice number; if empty, voucher_name uses the ERPNext invoice name."
					)}</p>
					<p>${__("Use these technical variable names unchanged in the filename template.")}</p>
					<p><b>${__(
						"Available variables"
					)}:</b> company, voucher_type, voucher_type_code, voucher_name, invoice_number, external_invoice_number, bill_no, posting_date_yyyymmdd, party, party_name, return_against, attachment_no, original_stem, extension.</p>
					<p>${__(
						"Use Test Sales Invoice Filename or Test Purchase Invoice Filename in the settings form to preview the corresponding template. Save changes and refresh the export preview afterwards."
					)}</p>
				</section>
				<section id="export" class="frappe-card">
					<h2>${__("Run Export")}</h2>
					<ol start="9">
						<li>
							<h3>${__("Prepare the invoices and documents")}</h3>
							<p>${__(
								"Use submitted Sales and Purchase Invoices of the selected Company. Draft and cancelled invoices are excluded. Check posting dates, item income or expense accounts, customer or supplier, tax details and populated dimensions. Purchase Invoice document dates may differ from posting dates; the export period and mapping validity always use posting dates."
							)}</p>
							<p>${__(
								"Attach the invoice document directly to the invoice using its attachments area. By default, Purchase Invoices need an attachment and Sales Invoices do not. A sales PDF can be generated only when the setting is enabled and no attachment exists. All attached files are checked, so an unsupported or unreadable extra attachment can also block the export."
							)}</p>
							<div class="bmd-help-actions">
								<button class="btn btn-default" data-route="List/Sales Invoice">${__(
									"Open Sales Invoices"
								)}</button>
								<button class="btn btn-default" data-route="List/Purchase Invoice">${__(
									"Open Purchase Invoices"
								)}</button>
							</div>
						</li>
						<li>
							<h3>${__("Run the Missing Mappings report")}</h3>
							<p>${__(
								"Select Company, From Date and To Date in Missing Mappings. Leave Voucher Type empty to check both invoice types, or select one. Open the invoice links in the results, correct missing or ambiguous mappings and run the report again until the relevant invoices have no reported errors."
							)}</p>
							<p>${__(
								"This report checks mappings, attachments and invoice accounting, including previously exported invoices. After correcting the issues, refresh the export preview. Further amount checks require valid mappings; CSV field checks run during file generation."
							)}</p>
							<button class="btn btn-default" data-route="query-report/BMD Missing Mappings">${__(
								"Missing Mappings"
							)}</button>
						</li>
						<li>
							<h3>${__("Create the first preview")}</h3>
							<p>${__(
								"For the first export, use a short date range with a few invoices that you can check individually. Open the BMD Export Assistant, select the configured Company and enter From Date and To Date. Both dates are included and From Date must not be later than To Date. For example, use 01.09.2026 to 02.09.2026 for a small initial selection. Select at least one invoice type and choose Create Preview."
							)}</p>
							<p>${__(
								"Sales Invoices and Purchase Invoices are both selected by default. One export run produces one ZIP with a shared CSV and all documents of the selected types. For separate sales and purchase ZIPs, create two export runs and select only the respective invoice type in each."
							)}</p>
							<p>${__(
								"The assistant opens a BMD Export Batch. In its linked BMD Export Batch Items, check the selected invoices, totals, errors and warnings. Document Hashes shows the final attachment names. Filter the batch-item list by Batch if you open it separately. The preview also checks documents, exported filenames, booking totals and reconciliation with the general ledger. CSV field-length and encoding errors can still appear when the export files are generated."
							)}</p>
							<p>${__(
								"Previously completed exports are excluded from a normal new preview. If no invoices are found, check posting dates, submission status, Company, permissions and previous exports."
							)}</p>
							<div class="bmd-help-actions">
								<button class="btn btn-primary" data-page="bmd-export-assistant">${__(
									"Open Export Assistant"
								)}</button>
								<button class="btn btn-default" data-route="List/BMD Export Batch Item">${__(
									"Open Batch Items"
								)}</button>
							</div>
						</li>
						<li>
							<h3>${__("Resolve errors until the batch is Ready")}</h3>
							<p>${__(
								"If the status is Invalid, read Validation Log in the batch and Errors in its batch items. Correct the affected settings, mappings, invoices or attachments, then choose Refresh Preview in the same batch. Repeat until the status is Ready and the invoice selection and totals are correct. Only Ready batches show Generate Export."
							)}</p>
						</li>
						<li>
							<h3>${__("Generate and download the export")}</h3>
							<p>${__(
								"Choose Generate Export in the Ready batch. The status changes to Generating while the background job creates the files. Wait for Completed; reload the batch form if necessary. If generation fails or reports changed source data, correct the cause and use Refresh Preview before generating again."
							)}</p>
							<p>${__(
								"In the completed batch, open Transport ZIP to download the CSV together with all referenced documents. BMD CSV downloads only the booking file. The files require your ERPNext access permissions. Completed means that the files were created; it does not mean they have been imported into BMD."
							)}</p>
							<p>${__(
								"Unzip the transport package and import the CSV in NTCS as described below. Keep the CSV and documents together. The current workflow provides downloads; it does not upload the files to BMD Cloud."
							)}</p>
						</li>
					</ol>
				</section>
				<section id="bmd-import" class="frappe-card">
					<h2>${__("Import into BMD NTCS")}</h2>
					<ol>
						<li>${__("Download the completed transport ZIP.")}</li>
						<li>${__("Unzip CSV and documents into the same folder.")}</li>
						<li>${__("Start the booking import in BMD NTCS and select only buchungen.csv.")}</li>
						<li>${__(
							"Check booking symbols, tax codes, split groups, KORE rows, totals and document links in the BMD preview."
						)}</li>
					</ol>
				</section>
				<section id="errors" class="frappe-card">
					<h2>${__("Troubleshooting")}</h2>
					<ul>
						<li><code>MISSING_MAPPING</code>: ${__(
							"Create a valid mapping for the Company and posting date."
						)}</li>
						<li><code>AMBIGUOUS_MAPPING</code>: ${__("Remove an overlap or assign a unique priority.")}</li>
						<li><code>ATTACHMENT_*</code>: ${__(
							"Check requirement, file size, extension, MIME type and readability."
						)}</li>
						<li><code>ENCODING_ERROR</code>: ${__(
							"Choose UTF-8 or change characters that cannot be represented by CP1252."
						)}</li>
						<li><code>*_RECONCILIATION_FAILED</code>: ${__(
							"Check invoice totals, item tax details, mapping amount sources and GL entries."
						)}</li>
					</ul>
					<p>${__(
						"A failed batch can be validated again. A completed batch is immutable; managers create a separate re-export revision."
					)}</p>
				</section>
			</main>
		</div>`
	).appendTo(page.body);

	const links = content.find(".bmd-help-nav-links");
	chapters.forEach(([id, label], index) => {
		$(`<a href="#${id}" class="bmd-help-nav-link ${index === 0 ? "active" : ""}">${label}</a>`)
			.appendTo(links)
			.on("click", function (event) {
				event.preventDefault();
				content.find(".bmd-help-nav-link").removeClass("active");
				$(this).addClass("active");
				content.find(`#${id}`)[0].scrollIntoView({ behavior: "smooth", block: "start" });
				history.replaceState(null, "", `#${id}`);
			});
	});

	content.on("click", ".bmd-mapping-shortcuts a", function (event) {
		event.preventDefault();
		content.find(`.bmd-help-nav-link[href="${$(this).attr("href")}"]`).trigger("click");
	});

	content.on("click", "[data-route]", function () {
		const [view, doctype] = $(this).data("route").split("/");
		frappe.set_route(view, doctype);
	});
	content.on("click", "[data-page]", function () {
		frappe.set_route($(this).data("page"));
	});

	const selected = window.location.hash.slice(1);
	if (chapters.some(([id]) => id === selected)) {
		setTimeout(
			() => content.find(`.bmd-help-nav-link[href="#${selected}"]`).trigger("click"),
			0
		);
	}
};
