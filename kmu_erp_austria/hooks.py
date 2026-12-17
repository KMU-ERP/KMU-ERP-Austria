app_name = "kmu_erp_austria"
app_title = "Kmu Erp Austria"
app_publisher = "RAN Soft GmbH & Co KG"
app_description = "Frappe app with austrian default settings"
app_email = "office@ransoft.at"
app_license = "mit"


# Fixtures
# Native seeding preserves existing roles, layouts and master-data child rows.
# Frappe imports every physical fixtures/*.json using a forced reload.
fixtures = []

# Apps
# ------------------

required_apps = ["erpnext"]

# Each item in the list will be shown as an app in the apps page
# add_to_apps_screen = [
# 	{
# 		"name": "kmu_erp_austria",
# 		"logo": "/assets/kmu_erp_austria/logo.png",
# 		"title": "Kmu Erp Austria",
# 		"route": "/kmu_erp_austria",
# 		"has_permission": "kmu_erp_austria.api.permission.has_app_permission"
# 	}
# ]

# Includes in <head>
# ------------------

# include js, css files in header of desk.html
app_include_css = "/assets/kmu_erp_austria/css/bmd_export.css"
app_include_js = [
	"/assets/kmu_erp_austria/js/bmd_mapping_help.js",
	"/assets/kmu_erp_austria/js/bmd_desktop.js",
]

boot_session = "kmu_erp_austria.bmd_export.desktop.configure_bmd_navigation"

# include js, css files in header of web template
# web_include_css = "/assets/kmu_erp_austria/css/kmu_erp_austria.css"
# web_include_js = "/assets/kmu_erp_austria/js/kmu_erp_austria.js"

# include custom scss in every website theme (without file extension ".scss")
# website_theme_scss = "kmu_erp_austria/public/scss/website"

# include js, css files in header of web form
# webform_include_js = {"doctype": "public/js/doctype.js"}
# webform_include_css = {"doctype": "public/css/doctype.css"}

# include js in page
# page_js = {"page" : "public/js/file.js"}

# include js in doctype views
doctype_js = {
	"Item": "public/js/account_suggestion_dialog.js",
	"Purchase Invoice": "public/js/account_suggestion_dialog.js",
	"Customer": "public/js/bmd_party_mapping_action.js",
	"Supplier": "public/js/bmd_party_mapping_action.js",
	"BMD Account": "public/js/bmd_form.js",
	"BMD Account Mapping": "public/js/bmd_form.js",
	"BMD Dimension Mapping": "public/js/bmd_form.js",
	"BMD Export Batch": [
		"public/js/bmd_form.js",
		"public/js/bmd_export_errors.js",
		"public/js/bmd_account_preview.js",
	],
	"BMD Export Batch Item": ["public/js/bmd_form.js", "public/js/bmd_account_preview.js"],
	"BMD Export Profile": "public/js/bmd_form.js",
	"BMD Export Settings": "public/js/bmd_form.js",
	"BMD Module Settings": "public/js/bmd_form.js",
	"BMD Party Mapping": ["public/js/bmd_form.js", "public/js/bmd_party_import.js"],
	"BMD Tax Mapping": "public/js/bmd_form.js",
	"BMD Tax Code": "public/js/bmd_form.js",
	"Account Suggestion Rule": "public/js/bmd_form.js",
	"Account Suggestion Source": "public/js/bmd_form.js",
}
doctype_list_js = {
	"BMD Party Mapping": "public/js/bmd_party_import.js",
	"BMD Account": "public/js/bmd_account_mapping.js",
	"BMD Account Mapping": "public/js/bmd_account_mapping.js",
}
# doctype_tree_js = {"doctype" : "public/js/doctype_tree.js"}
# doctype_calendar_js = {"doctype" : "public/js/doctype_calendar.js"}

# Svg Icons
# ------------------
# include app icons in desk
app_include_icons = "/assets/kmu_erp_austria/icons/bmd-icons.svg"

# Home Pages
# ----------

# application home page (will override Website Settings)
# home_page = "login"

# website user home page (by Role)
# role_home_page = {
# 	"Role": "home_page"
# }

# Generators
# ----------

# automatically create page for each record of this doctype
# website_generators = ["Web Page"]

# automatically load and sync documents of this doctype from downstream apps
# importable_doctypes = [doctype_1]

# Jinja
# ----------

# add methods and filters to jinja environment
# jinja = {
# 	"methods": "kmu_erp_austria.utils.jinja_methods",
# 	"filters": "kmu_erp_austria.utils.jinja_filters"
# }

# Preserve print metadata and supplier part numbers with Frappe's native renderer.
pdf_body_html = "kmu_erp_austria.setup.print_rendering.pdf_body_html"

# Installation
# ------------

after_install = [
	"kmu_erp_austria.setup.address_templates.ensure_address_templates",
	"kmu_erp_austria.setup.print_formats.ensure_print_formats",
	"kmu_erp_austria.setup.account_plan.register_account_plan_in_wizard",
	"kmu_erp_austria.setup.tax_setup.ensure_tax_configuration",
	"kmu_erp_austria.bmd_export.setup.ensure_bmd_export_defaults",
	"kmu_erp_austria.bmd_export.desktop.ensure_bmd_desktop_settings",
]
after_migrate = [
	"kmu_erp_austria.install.after_migrate",
	"kmu_erp_austria.bmd_export.desktop.ensure_bmd_desktop_settings",
]

# Uninstallation
# ------------

# before_uninstall = "kmu_erp_austria.uninstall.before_uninstall"
# after_uninstall = "kmu_erp_austria.uninstall.after_uninstall"

# Integration Setup
# ------------------
# To set up dependencies/integrations with other apps
# Name of the app being installed is passed as an argument

# before_app_install = "kmu_erp_austria.utils.before_app_install"
# after_app_install = "kmu_erp_austria.utils.after_app_install"

# Integration Cleanup
# -------------------
# To clean up dependencies/integrations with other apps
# Name of the app being uninstalled is passed as an argument

# before_app_uninstall = "kmu_erp_austria.utils.before_app_uninstall"
# after_app_uninstall = "kmu_erp_austria.utils.after_app_uninstall"

# Desk Notifications
# ------------------
# See frappe.core.notifications.get_notification_config

# notification_config = "kmu_erp_austria.notifications.get_notification_config"

# Permissions
# -----------
# Permissions evaluated in scripted ways

# permission_query_conditions = {
# 	"Event": "frappe.desk.doctype.event.event.get_permission_query_conditions",
# }
#
# has_permission = {
# 	"Event": "frappe.desk.doctype.event.event.has_permission",
# }

# Document Events
# ---------------
# Hook on document methods and events

doc_events = {
	"Module Def": {"on_trash": "kmu_erp_austria.bmd_export.setup.remove_purchase_voucher_field"},
	"Accounts Settings": {
		"validate": "kmu_erp_austria.setup.country_tax_rules.validate_item_tax_settings",
	},
	"Quotation": {"before_submit": "kmu_erp_austria.setup.country_tax_rules.validate_country_tax_selection"},
	"Sales Order": {
		"before_submit": "kmu_erp_austria.setup.country_tax_rules.validate_country_tax_selection"
	},
	"Delivery Note": {
		"before_submit": "kmu_erp_austria.setup.country_tax_rules.validate_country_tax_selection"
	},
	"Sales Invoice": {
		"before_submit": "kmu_erp_austria.setup.country_tax_rules.validate_country_tax_selection"
	},
	"Supplier Quotation": {
		"before_submit": "kmu_erp_austria.setup.country_tax_rules.validate_country_tax_selection"
	},
	"Purchase Order": {
		"before_submit": "kmu_erp_austria.setup.country_tax_rules.validate_country_tax_selection"
	},
	"Purchase Receipt": {
		"before_submit": "kmu_erp_austria.setup.country_tax_rules.validate_country_tax_selection"
	},
	"Purchase Invoice": {
		"before_submit": "kmu_erp_austria.setup.country_tax_rules.validate_country_tax_selection"
	},
	"BMD Export Settings": {
		"on_update": "kmu_erp_austria.bmd_export.desktop.sync_bmd_desktop_visibility",
		"after_delete": "kmu_erp_austria.bmd_export.desktop.sync_bmd_desktop_visibility",
	},
	"Desktop Layout": {
		"before_save": "kmu_erp_austria.bmd_export.desktop.enforce_bmd_desktop_layout_visibility"
	},
	"Company": {
		"validate": "kmu_erp_austria.setup.party_group_tax_rules.validate_third_country_rules",
		"before_save": "kmu_erp_austria.setup.letter_head.before_company_save",
		"on_update": [
			"kmu_erp_austria.setup.tax_setup.on_company_update",
		],
	},
}

# Scheduled Tasks
# ---------------

scheduler_events = {
	# 	"all": [
	# 		"kmu_erp_austria.tasks.all"
	# 	],
	"daily": ["kmu_erp_austria.bmd_export.services.retention.cleanup_expired_artifacts"],
	# 	"hourly": [
	# 		"kmu_erp_austria.tasks.hourly"
	# 	],
	# 	"weekly": [
	# 		"kmu_erp_austria.tasks.weekly"
	# 	],
	# 	"monthly": [
	# 		"kmu_erp_austria.tasks.monthly"
	# 	],
}

# Testing
# -------

# before_tests = "kmu_erp_austria.install.before_tests"

# Extend DocType Class
# ------------------------------
#
# Specify custom mixins to extend the standard doctype controller.
extend_doctype_class = {
	"Company": ["kmu_erp_austria.setup.company.CompanyTaxSetupMixin"],
}

# Overriding Methods
# ------------------------------
#
override_whitelisted_methods = {
	"erpnext.accounts.party.set_taxes": "kmu_erp_austria.setup.native_tax_context.set_taxes",
	"erpnext.accounts.party.get_party_details": "kmu_erp_austria.setup.native_tax_context.get_party_details",
}
#
# each overriding function accepts a `data` argument;
# generated from the base implementation of the doctype dashboard,
# along with any modifications made in other Frappe apps
# override_doctype_dashboards = {
# 	"Task": "kmu_erp_austria.task.get_dashboard_data"
# }

# exempt linked doctypes from being automatically cancelled
#
# auto_cancel_exempted_doctypes = ["Auto Repeat"]

# Ignore links to specified DocTypes when deleting documents
# -----------------------------------------------------------

# ignore_links_on_delete = ["Communication", "ToDo"]

# Request Events
# ----------------
# before_request = ["kmu_erp_austria.utils.before_request"]
# after_request = ["kmu_erp_austria.utils.after_request"]

# Job Events
# ----------
# before_job = ["kmu_erp_austria.utils.before_job"]
# after_job = ["kmu_erp_austria.utils.after_job"]

# User Data Protection
# --------------------

# user_data_fields = [
# 	{
# 		"doctype": "{doctype_1}",
# 		"filter_by": "{filter_by}",
# 		"redact_fields": ["{field_1}", "{field_2}"],
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_2}",
# 		"filter_by": "{filter_by}",
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_3}",
# 		"strict": False,
# 	},
# 	{
# 		"doctype": "{doctype_4}"
# 	}
# ]

# Authentication and authorization
# --------------------------------

# auth_hooks = [
# 	"kmu_erp_austria.auth.validate"
# ]

# Automatically update python controller files with type annotations for this app.
# export_python_type_annotations = True

# default_log_clearing_doctypes = {
# 	"Logging DocType Name": 30  # days to retain logs
# }

# Translation
# ------------
# List of apps whose translatable strings should be excluded from this app's translations.
# ignore_translatable_strings_from = []
