import frappe
import click

DEFAULT_ACCOUNTS = [
	{
		"field_name": "default_cash_account",
		"account_name": "2700 - Kassenbestand"
	},
	{
		"field_name": "default_receivable_account",
		"account_name": "2000 - Forderungen aus Lieferungen und Leistungen Inland"
	},
	{
		"field_name": "default_payable_account",
		"account_name": "3300 - Verbindlichkeiten aus Lieferungen und Leistungen Inland"
	},
	{
		"field_name": "default_expense_account",
		"account_name": "5050 - Wareneinsatz"
	},
	{
		"field_name": "default_income_account",
		"account_name": "4000 - Erlöse 20 %"
	},
	{
		"field_name": "default_discount_account",
		"account_name": "4400 - Skontoaufwand 20 %"
	},
	{
		"field_name": "exchange_gain_loss_account",
		"account_name": "5860 - Kursverluste Fremdwährungstransaktionen"
	},
	{
		"field_name": "default_deferred_revenue_account",
		"account_name": "3900 - Passive Rechnungsabgrenzungsposten"
	},
	{
		"field_name": "default_deferred_expense_account",
		"account_name": "2900 - aktive Rechnungsabgrenzungsposten"
	},
	{
		"field_name": "accumulated_depreciation_account",
		"account_name": "0695 - Kumulierte Abschreibungen Sachanlagen"
	},
	{
		"field_name": "depreciation_expense_account",
		"account_name": "7020 - Abschreibungen auf Sachanlagen"
	},
	{
		"field_name": "disposal_account",
		"account_name": "7820 - Buchwert abgegangener Anlagen"
	},
	{
		"field_name": "capital_work_in_progress_account",
		"account_name": "0710 - Anlagen in Bau"
	},
	{
		"field_name": "stock_received_but_not_billed",
		"account_name": "3310 - Verbindlichkeiten, nicht fakturierte Leistungen"
	}
]

# Match the native Company form's account semantics and this chart's defaults.
# A matching number in a different chart is not sufficient on its own.
DEFAULT_ACCOUNT_FILTERS = {
	"default_cash_account": {"root_type": "Asset", "account_type": "Cash"},
	"default_receivable_account": {"root_type": "Asset", "account_type": "Receivable"},
	"default_payable_account": {"root_type": "Liability", "account_type": "Payable"},
	"default_expense_account": {"root_type": "Expense"},
	"default_income_account": {"root_type": "Income"},
	"default_discount_account": {"root_type": "Income"},
	"exchange_gain_loss_account": {"root_type": "Expense"},
	"default_deferred_revenue_account": {"root_type": "Liability"},
	"default_deferred_expense_account": {"root_type": "Asset"},
	"accumulated_depreciation_account": {"root_type": "Asset", "account_type": "Accumulated Depreciation"},
	"depreciation_expense_account": {"root_type": "Expense", "account_type": "Depreciation"},
	"disposal_account": {"root_type": "Expense"},
	"capital_work_in_progress_account": {"root_type": "Asset", "account_type": "Capital Work in Progress"},
	"stock_received_but_not_billed": {"root_type": "Liability", "account_type": "Stock Received But Not Billed"},
}


def set_default_accounts_to_company(company_name):
	if not frappe.db.exists("Company", company_name):
		return
	company = frappe.get_doc("Company", company_name)
	if company.country not in ("Austria", "Österreich"):
		return
	changed = False

	for account in DEFAULT_ACCOUNTS:
		field_name = account["field_name"]
		if company.get(field_name):
			continue
		number = account["account_name"].split(" - ", 1)[0]
		candidate = frappe.db.get_value("Account", {
			"company": company_name, "account_number": number, "is_group": 0, "disabled": 0,
			**DEFAULT_ACCOUNT_FILTERS[field_name],
		}, ["name", "account_currency"], as_dict=True)
		if candidate and (candidate.account_currency or company.default_currency) == company.default_currency:
			company.set(field_name, candidate.name)
			changed = True

	if changed:
		company.save(ignore_permissions=True)
		click.echo(click.style(f"  Missing default accounts for '{company_name}' assigned.", fg="green"))
