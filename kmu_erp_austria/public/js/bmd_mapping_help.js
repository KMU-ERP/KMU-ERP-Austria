(() => {
 frappe.provide("frappe.bmd_mapping_help");
 const cards = [
  {
    "id": "mapping-accounts",
    "doctype": "BMD Account Mapping",
    "title": "5. Income and expense accounts",
    "purpose": "Which BMD account should receive the revenue or expense on an invoice item?",
    "steps": [
      "Select the invoice company. Import its BMD accounts first if they are not yet available.",
      "Select the ERPNext income or expense account used on the invoice item, then select the matching BMD account.",
      "Keep Active enabled. For a general rule, leave Country, Tax Category and Item Group empty and keep Priority at 0. Save."
    ],
    "examples": [
      {
        "title": "Examples from your Austrian standard chart",
        "headers": [
          "ERPNext invoice item account",
          "BMD target account (example)",
          "Used for"
        ],
        "rows": [
          [
            "4000 – Revenue 20%",
            "4000",
            "Sales invoice revenue"
          ],
          [
            "5000 – Purchases 20%",
            "5000",
            "Purchase invoice goods"
          ],
          [
            "7600 – Office supplies and printed materials",
            "7600",
            "Purchase invoice office supplies"
          ]
        ]
      }
    ],
    "extra": [
      "These ERPNext account numbers and names come from the supplied standard chart. Select the full account name for your company, including its company suffix. The BMD target numbers are examples; select the account actually imported for that company.",
      "Shortcut: Automatically Map Accounts matches existing ERPNext and BMD account numbers. Review unmatched accounts afterwards. Existing mappings are preserved.",
      "Special rule: add Country Austria only when Austrian invoices require a different target. All filled conditions must match. A rule with more matching conditions wins before Priority is compared."
    ],
    "mistakes": [
      "Do not select a receivable, payable or VAT account here. This mapping uses the item income/expense account and supplies the BMD contra account. Customer and supplier accounts belong in Party Mappings."
    ]
  },
  {
    "id": "mapping-parties",
    "doctype": "BMD Party Mapping",
    "title": "6. Customers and suppliers",
    "purpose": "Which BMD person account belongs to this customer or supplier?",
    "steps": [
      "Select Company, then Customer or Supplier and the exact ERPNext customer or supplier.",
      "If the BMD number is known, enter it. For a new mapping, leave the number empty to assign the next free number on saving.",
      "Keep Active enabled and save. You can find the assigned number in BMD Person Account."
    ],
    "examples": [
      {
        "title": "Manual mapping or automatic number",
        "headers": [
          "Party Type",
          "Party",
          "Entry",
          "Result"
        ],
        "rows": [
          [
            "Customer",
            "Example Customer",
            "200042",
            "Uses the existing BMD number 200042."
          ],
          [
            "Supplier",
            "New Supplier",
            "Leave empty",
            "Counter 300042 → new account 300043, if free."
          ]
        ]
      },
      {
        "title": "File import example: suppliers",
        "csv": "konto;name;strasse;plz;ort;land\n300042;Musterlieferant GmbH;Hauptstrasse 1;1010;Wien;AT\n300007;Beispielhandel GmbH;Marktplatz 2;4020;Linz;AT",
        "note": "Both names must match existing ERPNext suppliers uniquely, or enable Create Missing ERPNext Parties. The supplier group is optional. With an initial counter of 299999, this import sets it to 300042; the next new number is 300043. Row order does not matter."
      }
    ],
    "extra": [
      "For many parties, use Import Customers or Suppliers. Choose BMD File to take over numbers from CSV/XLSX, or ERPNext to assign numbers to existing parties without mappings. Preview, check the rows and proposed counter, then apply the import.",
      "File columns: konto plus name or erpnext_id; uidnummer is optional. Use erpnext_id when names are ambiguous. For customers, select Customer and use customer numbers, for example 200042.",
    "Optional address columns: strasse, adresszusatz, plz, ort, land and bundesland. Street and city are required when supplying an address. Country accepts ISO codes such as AT or country names; if empty, the company country is used. New addresses are linked to the party, identical addresses are reused, and existing addresses are preserved.",
    "To import the remaining valid rows despite incomplete addresses, enable Skip Invalid Rows in the preview. Invalid rows are skipped completely, including their parties, mappings and addresses. The result lists skipped rows for correction and a later import.",
      "The company settings define the ranges: customers 200000–299999 and suppliers 300000–399999 by default. The counter is the last assigned number, initially range start minus one. Imports raise it to the highest imported number in the range and never lower it. Existing mappings are preserved.",
    "Counters can be reset manually in BMD Export Settings. Example: after importing special account 299999, reset the customer counter to 200163 to continue at the first free number from 200164. Existing mapped numbers, including inactive mappings, are skipped. ERPNext imports preserve this reset; file imports still raise the counter to the highest imported number."
    ],
    "mistakes": [
      "Automatic numbering happens when a mapping is saved or the ERPNext import is applied, not when a supplier is created. A mapping alone does not create an account in BMD. Coordinate the number range and account creation in BMD once before using new numbers.",
      "Import conflicts must be corrected before applying. The same account number cannot belong to different parties in one company."
    ]
  },
  {
    "id": "mapping-taxes",
    "doctype": "BMD Tax Mapping",
    "title": "7. Taxes",
    "purpose": "Which tax treatment should BMD use for this invoice item?",
    "steps": [
      "Select Company and choose Sales for a sales invoice or Purchase for a purchase invoice. Enter the tax rate, for example 20, not 0.20.",
      "Select the ERPNext tax account from the invoice tax row. This distinguishes tax components with the same rate. Add Country or Tax Category only if the rule needs that restriction.",
      "Enter the BMD tax code confirmed for this case and select the amount source and sign rule. Check the component and gross-amount options using the examples below, then save."
    ],
    "examples": [
      {
        "title": "Example settings for ordinary invoices",
        "headers": [
          "Field",
          "Sale at 20%",
          "Purchase at 20%"
        ],
        "rows": [
          [
            "Transaction Type",
            "Sales",
            "Purchase"
          ],
          [
            "Tax Rate",
            "20",
            "20"
          ],
          [
            "ERPNext Tax Account",
            "Output VAT account from invoice",
            "Input VAT account from invoice"
          ],
          [
            "BMD Tax Code",
            "Confirmed sales tax code",
            "Confirmed input tax code"
          ],
          [
            "Tax Amount Source",
            "ERP Item Tax Detail",
            "ERP Item Tax Detail"
          ],
          [
            "BMD Tax Sign Rule",
            "Standard Output Tax",
            "Standard Input Tax"
          ],
          [
            "Use as BMD Tax Component",
            "Enabled",
            "Enabled"
          ],
          [
            "Tax Included in BMD Amount",
            "Enabled",
            "Enabled"
          ],
          [
            "Input Tax Deductible",
            "Not relevant for sales",
            "Enabled for this deductible-tax example"
          ]
        ]
      },
      {
        "title": "Amount example",
        "headers": [
          "Item net amount",
          "Invoice tax",
          "Gross booking amount"
        ],
        "rows": [
          [
            "100,00 EUR",
            "20,00 EUR",
            "120,00 EUR"
          ]
        ],
        "note": "This illustrates the amount calculation when Tax Included in BMD Amount is enabled. The exported tax sign follows the selected sign rule."
      }
    ],
    "extra": [
      "Amount source: ERP Item Tax Detail uses the tax already calculated for each ERPNext item. Net Amount x Rate calculates it from net amount and rate. Zero supplies a tax amount of zero.",
      "For a confirmed tax-free case, use rate 0, amount source Zero and sign rule Zero, and enter the code for the specific exemption. If the invoice has no tax row, leave ERPNext Tax Account empty.",
      "For several tax components, create a matching rule for each ERPNext tax account. Exactly one component per invoice item must have Use as BMD Tax Component enabled.",
      "Reverse charge and intra-community acquisition may need Output-side Tax and components excluded from the gross amount. OSS uses the destination-country, schema and UID fields. Use the agreed settings for each case. Input Tax Deductible documents the treatment; it does not calculate a deduction.",
      "Country Group matching values are Domestic, EU and Third Country. Country uses the customer or supplier address linked to the invoice. Sales and Purchase do not automatically take precedence over Both."
    ],
    "mistakes": [
      "Do not guess a BMD tax code from the account number or tax rate. Cases with the same rate can require different codes. Reduced rates and different treatments need separate matching rules.",
      "Two exported tax components cause an ambiguous-component error. A missing tax row or inconsistent item tax detail must be corrected on the invoice."
    ]
  },
  {
    "id": "mapping-dimensions",
    "doctype": "BMD Dimension Mapping",
    "title": "8. Cost centers, projects and dimensions",
    "purpose": "How should an ERPNext cost center, project or custom dimension be translated into a BMD cost-accounting value?",
    "steps": [
      "Open the invoice item and check its cost center, project and custom accounting dimensions. Even an automatically filled cost center needs a mapping.",
      "Select Company and Source Type. Copy the exact stored ERPNext value into ERPNext Value. For a custom dimension, also enter its fieldname.",
      "Select the BMD target field and enter its BMD value. Keep Active enabled and save."
    ],
    "examples": [
      {
        "title": "Three mapping examples",
        "headers": [
          "Source Type",
          "ERPNext Value",
          "Accounting Dimension Field",
          "BMD Target Field",
          "BMD Value"
        ],
        "rows": [
          [
            "Cost Center",
            "Hauptkostenstelle - KMU",
            "—",
            "kost",
            "100"
          ],
          [
            "Project",
            "PROJ-0001",
            "—",
            "kotraeger",
            "2026-01"
          ],
          [
            "Accounting Dimension",
            "Wien",
            "business_unit",
            "kogeschaeftsbereich",
            "10"
          ]
        ]
      },
      {
        "title": "Which target field should I choose?",
        "headers": [
          "BMD Target Field",
          "Meaning"
        ],
        "rows": [
          [
            "kost",
            "Cost center"
          ],
          [
            "kotraeger",
            "Cost object"
          ],
          [
            "koabteilung",
            "Department"
          ],
          [
            "kodimension",
            "Dimension"
          ],
          [
            "kogeschaeftsbereich",
            "Business area"
          ]
        ]
      }
    ],
    "extra": [
      "The example source values and BMD values are fictitious. Use the actual stored cost-center name or project ID from your invoice, including any company suffix. Custom dimension fieldnames are technical values, for example business_unit.",
      "If no source dimensions are populated, no dimension mapping is required. A default BMD cost center in the settings does not replace a mapping for a populated ERPNext source."
    ],
    "mistakes": [
      "ERPNext Value must match exactly. A display label can differ from the stored value. Two sources, such as cost center and project, must not supply different values for the same BMD target field."
    ]
  }
];
 const labels = {
  "steps": "How to set it up",
  "examples": "Examples",
  "details": "More details and special cases",
  "mistakes": "Common mistakes",
  "open": "Open mappings",
  "help": "Help with examples",
  "common": "Settings shared by all mappings",
  "purpose": "Choose the mapping you need",
  "check": "Check the result"
};
 const common = [
  "Company: always select the company of the invoice. Keep Active enabled so the rule can be used.",
  "Validity: leave both dates empty for an unlimited rule. Dates refer to the posting date and include both boundary dates. Example: old rule ends 31.12.2026, new rule starts 01.01.2027.",
  "Priority: start with 0. Higher values win between equally specific rules. Account and tax rules first compare the number of filled matching conditions. Equally ranked overlapping rules block the export.",
  "After saving, open the affected export run and choose Refresh Preview. A mapping change is reflected only after the preview is refreshed."
];
 const check = "Start with one sales invoice and one purchase invoice. Check the person account, contra account, tax and dimensions in the preview. For Missing Mapping, check Company, Active, posting date and source values. For Ambiguous Mapping, remove an overlap or give equally specific rules different priorities.";
 const escape = value => frappe.utils.escape_html(String(value ?? ""));
 const text = value => escape(__(value));
 const list = (items, tag = "ul") => `<${tag}>${items.map(item => `<li>${text(item)}</li>`).join("")}</${tag}>`;
 const example = item => `<div class="bmd-mapping-example"><h4>${text(item.title)}</h4>${item.csv
  ? `<pre><code>${escape(item.csv)}</code></pre>`
  : `<div class="bmd-mapping-table-wrap"><table class="table table-bordered"><thead><tr>${item.headers.map(h => `<th scope="col">${text(h)}</th>`).join("")}</tr></thead><tbody>${item.rows.map(row => `<tr>${row.map(cell => `<td>${text(cell)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`}${item.note ? `<p>${text(item.note)}</p>` : ""}</div>`;
 const render = (card, actions = true) => `<article id="${card.id}" class="bmd-mapping-guide">
  <h3>${text(card.title)}</h3><p class="bmd-mapping-purpose">${text(card.purpose)}</p>
  <h4>${text(labels.steps)}</h4>${list(card.steps, "ol")}
  <h4>${text(labels.examples)}</h4>${card.examples.map(example).join("")}
  <details><summary>${text(labels.details)}</summary>${list(card.extra)}</details>
  <details><summary>${text(labels.mistakes)}</summary>${list(card.mistakes)}</details>
  ${actions ? `<button class="btn btn-default" data-route="List/${card.doctype}">${text(labels.open)}</button>` : ""}
 </article>`;
 const shared = () => `<details class="bmd-mapping-common"><summary>${text(labels.common)}</summary>${list(common)}</details>`;
 frappe.bmd_mapping_help.render = () => `<p>${text(labels.purpose)}</p>
  <nav class="bmd-mapping-shortcuts" aria-label="${text(labels.purpose)}">${cards.map(c => `<a href="#${c.id}">${text(c.title)}</a>`).join("")}</nav>
  ${shared()}${cards.map(c => render(c)).join("")}<h3>${text(labels.check)}</h3><p>${text(check)}</p>`;
 frappe.bmd_mapping_help.show = doctype => {
  const card = cards.find(c => c.doctype === doctype);
  if (!card) return;
  const dialog = new frappe.ui.Dialog({title: __(labels.help), size: "extra-large", fields: [{fieldname: "guide", fieldtype: "HTML"}]});
  dialog.fields_dict.guide.$wrapper.html(`${render(card, false)}${shared()}<p>${text(check)}</p>`);
  dialog.show();
 };
 frappe.bmd_mapping_help.attach = frm => {
  const card = cards.find(c => c.doctype === frm.doctype);
  if (!card || !frm.layout?.wrapper) return;
  frm.layout.wrapper.find(".bmd-mapping-quick-help").remove();
  const panel = $(`<aside class="bmd-mapping-quick-help"><p>${text(card.purpose)}</p><button type="button" class="btn btn-default btn-sm">${text(labels.help)}</button></aside>`);
  panel.find("button").on("click", () => frappe.bmd_mapping_help.show(frm.doctype));
  frm.layout.wrapper.prepend(panel);
 };
})();
