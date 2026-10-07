from __future__ import annotations

from decimal import Decimal, InvalidOperation

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, getdate

from kmu_erp_austria.bmd_export.services.account_suggestions import INELIGIBLE_ACCOUNT_TYPES
from kmu_erp_austria.bmd_export.services.validation import (
	validate_date_range,
	validate_link_company,
)


class AccountSuggestionRule(Document):
	def validate(self):
		validate_date_range(
			getdate(self.valid_from) if self.valid_from else None,
			getdate(self.valid_to) if self.valid_to else None,
		)
		self._validate_value_range()
		self._validate_expense_account()
		self._validate_standard_key()

	def _validate_value_range(self):
		limits = {}
		for fieldname, enabled_field, label in (
			("min_value", "use_min_value", _("Minimum Unit Value")),
			("max_value", "use_max_value", _("Maximum Unit Value")),
		):
			if not cint(self.get(enabled_field)):
				continue
			value = self.get(fieldname)
			if value is None or value == "":
				value = 0
			try:
				limit = Decimal(str(value))
			except InvalidOperation:
				frappe.throw(_("{0} must be a non-negative number.").format(label))
			if not limit.is_finite() or limit < 0:
				frappe.throw(_("{0} must be a non-negative number.").format(label))
			limits[fieldname] = limit
		if (
			"min_value" in limits
			and "max_value" in limits
			and limits["min_value"] > limits["max_value"]
		):
			frappe.throw(_("Minimum Unit Value must not exceed Maximum Unit Value."))

	def _validate_expense_account(self):
		if not self.account:
			return
		validate_link_company("Account", self.account, self.company, _("Expense Account"))
		account = frappe.get_cached_value(
			"Account", self.account, ["company", "disabled", "is_group", "report_type", "root_type", "account_type"], as_dict=True
		)
		if not account:
			frappe.throw(_("Expense Account does not exist."))
		if account.company != self.company:
			frappe.throw(_("Expense Account belongs to another company."))
		if account.disabled or account.is_group:
			frappe.throw(_("Expense Account must be an active individual account."))
		if account.report_type != "Profit and Loss" or account.root_type != "Expense":
			frappe.throw(_("Expense Account must be a profit and loss expense account."))
		if account.account_type in INELIGIBLE_ACCOUNT_TYPES:
			frappe.throw(_("Choose an expense account rather than a tax or inventory account."))

	def _validate_standard_key(self):
		self.standard_key = (self.standard_key or "").strip() or None
		if not self.standard_key or not self.company:
			return
		# Serialize checks per company so simultaneous inserts cannot duplicate a key.
		frappe.db.get_value("Company", self.company, "name", for_update=True)
		if frappe.db.exists(
			self.doctype,
			{
				"company": self.company,
				"standard_key": self.standard_key,
				"name": ["!=", self.name or ""],
			},
		):
			frappe.throw(_("A rule with this Standard Rule Key already exists for this company."))
