from __future__ import annotations

import re

import frappe
from frappe import _
from frappe.model.document import Document


def validate_tax_code(value) -> str:
	code = str(value or "").strip()
	if not re.fullmatch(r"[0-9]{1,4}", code):
		frappe.throw(_("BMD tax code must contain 1 to 4 digits."))
	return code


class BMDTaxCode(Document):
	def validate(self):
		self.tax_code = validate_tax_code(self.tax_code)
		if not self.is_new() and self.tax_code != self.name:
			frappe.throw(_("The BMD tax code cannot be changed. Create a new code instead."))
		self.description = (self.description or "").strip()
		if not self.description:
			frappe.throw(_("A description is required for the BMD tax code."))
