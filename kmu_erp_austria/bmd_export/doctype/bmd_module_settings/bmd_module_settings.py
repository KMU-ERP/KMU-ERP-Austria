from __future__ import annotations

from frappe.model.document import Document

from kmu_erp_austria.bmd_export.desktop import sync_bmd_desktop_visibility


class BMDModuleSettings(Document):
	def on_update(self):
		sync_bmd_desktop_visibility()
