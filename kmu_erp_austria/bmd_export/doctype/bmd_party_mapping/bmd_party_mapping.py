from __future__ import annotations

import frappe
from frappe import _
from frappe.model.document import Document

from kmu_erp_austria.bmd_export.services.party_numbering import (
	update_counter,
	validate_party_mapping_number,
)
from kmu_erp_austria.bmd_export.services.validation import (
	overlapping_mapping_exists,
	validate_date_range,
)


class BMDPartyMapping(Document):
	def validate(self):
		validate_date_range(self.valid_from, self.valid_to)
		if self.party_type not in {"Customer", "Supplier"}:
			frappe.throw(_("Party Type must be Customer or Supplier."))
		validate_party_mapping_number(self)
		if self.active and overlapping_mapping_exists(
			self, {"party_type": self.party_type, "party": self.party}, for_update=True
		):
			frappe.throw(_("An equally ranked party mapping overlaps this validity period."))

	def on_update(self):
		previous = self.get_doc_before_save()
		if not previous or any(
			self.get(field) != previous.get(field)
			for field in ("company", "party_type", "bmd_person_account")
		):
			update_counter(self.company, self.party_type, [self.bmd_person_account])
