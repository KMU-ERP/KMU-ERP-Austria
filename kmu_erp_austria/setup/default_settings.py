import click
import frappe

DEFAULT_PRINT_FORMATS = {
	"Quotation": "Angebot - KMU ERP Austria",
	"Sales Invoice": "Ausgangsrechnung - KMU ERP Austria",
	"Delivery Note": "Lieferschein - KMU ERP Austria",
	"Sales Order": "Auftrag - KMU ERP Austria",
	"Purchase Order": "Bestellung - KMU ERP Austria",
}


def import_default_settings():
	click.echo("  Importing default settings...")

	system = frappe.get_doc("System Settings")
	system.update(
		{
			"date_format": "dd.mm.yyyy",
			"number_format": "#.###,##",
			"currency_precision": "2",
			"rounding_method": "Commercial Rounding",
			"first_day_of_the_week": "Monday",
		}
	)
	system.save(ignore_permissions=True)
	accounts = frappe.get_doc("Accounts Settings")
	accounts.round_row_wise_tax = 1
	accounts.save(ignore_permissions=True)

	frappe.db.set_default("date_format", "dd.mm.yyyy")
	frappe.db.set_default("number_format", "#.###,##")
	frappe.db.set_default("currency_precision", "2")
	frappe.db.set_default("rounding_method", "Commercial Rounding")
	frappe.db.set_default("first_day_of_the_week", "Monday")

	_set_default_print_formats()

	frappe.clear_cache()
	click.echo(click.style("  Default settings imported.", fg="green"))


def _set_default_print_formats():
	for doctype, print_format in DEFAULT_PRINT_FORMATS.items():
		if not frappe.db.exists("Print Format", print_format):
			continue
		if frappe.get_meta(doctype).default_print_format:
			continue
		frappe.make_property_setter(
			{
				"doctype_or_field": "DocType",
				"doctype": doctype,
				"property": "default_print_format",
				"value": print_format,
				"property_type": "Data",
			}
		)
