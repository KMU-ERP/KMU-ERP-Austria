from __future__ import annotations

from frappe.model.document import Document

from kmu_erp_austria.bmd_export.services.account_suggestion_sources import (
	validate_source_dates,
	validate_source_key,
	validate_source_url,
)


class AccountSuggestionSource(Document):
	def validate(self):
		self.source_key = validate_source_key(self.source_key)
		self.url = validate_source_url(self.url)
		validate_source_dates(self)
