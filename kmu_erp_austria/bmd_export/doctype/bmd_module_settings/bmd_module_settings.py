from __future__ import annotations

from frappe.model.document import Document

from kmu_erp_austria.bmd_export.desktop import apply_bmd_desktop_visibility


class BMDModuleSettings(Document):
	def on_update(self):
		apply_bmd_desktop_visibility(bool(self.show_bmd_export_on_desk))
