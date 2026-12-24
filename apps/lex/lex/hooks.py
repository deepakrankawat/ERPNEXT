app_name = "lex"
app_title = "Lex"
app_publisher = "Lexocrates"
app_description = "Native legal operations and real-time communications for Lexocrates LPO"
app_email = "dev@lexocrates.com"
app_license = "mit"

# Apps
# ------------------

required_apps = ["erpnext"]
app_logo_url = "/assets/lex/images/lexocrates-logo-dark.svg"

# Show operations and messaging as separate Desk tabs. Installed-app ordering is
# maintained by install.ensure_app_is_first so both appear before ERPNext.
add_to_apps_screen = [
	{
		"name": "lex",
		"logo": "/assets/lex/images/lexocrates-mark-dark.png",
		"title": "LPO",
		"route": "/app/executive-workspace",
		"has_permission": "lex.permissions.can_access_operations_app",
	},
]

# Includes in <head>
# ------------------

app_include_css = [
	"/assets/lex/css/lexocrates_branding.css?v=20261016-1",
]

app_include_js = [
	"/assets/lex/js/lexocrates_realtime_transport.js?v=20260908-1",
	"/assets/lex/js/lexocrates_chat_sound.js?v=20260825-1",
	"/assets/lex/js/lexocrates_desk_navbar.js?v=20261001-1",
	"/assets/lex/js/lexocrates_email_inbox.js?v=20261007-1",
	"/assets/lex/js/lexocrates_communication_message.js?v=20261016-2",
	"/assets/lex/js/lexocrates_email_reply_routing.js?v=20261009-1",
	"/assets/lex/js/lexocrates_email_sender_name.js?v=20261007-1",
]

web_include_css = [
	"/assets/lex/css/lexocrates_branding.css?v=20261016-1",
]

# include custom scss in every website theme (without file extension ".scss")
# website_theme_scss = "lex/public/scss/website"

# include js, css files in header of web form
# webform_include_js = {"doctype": "public/js/doctype.js"}
# webform_include_css = {"doctype": "public/css/doctype.css"}

# include js in page
# page_js = {"page" : "public/js/file.js"}

# include js in doctype views
doctype_js = {
	"Employee": "public/js/employee_clearance.js",
	"LPO Matter": "public/js/lpo_job_chat.js",
	"LPO Job": "public/js/lpo_job_chat.js",
	"Account": "public/js/account_form_recovery.js",
	"Email Group": "public/js/email_group.js",
	"Email Campaign": "public/js/email_campaign.js",
	"Search Console Settings": "public/js/search_console_settings.js",
	"Lead": "public/js/lead_ai_email.js",
	"Email Template": "public/js/email_template.js",
}
doctype_list_js = {
	"Lead": "public/js/lead_list.js",
	"Communication": "public/js/communication_list.js",
}
doctype_tree_js = {
	"Account": "public/js/account_tree_recovery.js",
}
# doctype_calendar_js = {"doctype" : "public/js/doctype_calendar.js"}

# Svg Icons
# ------------------
# include app icons in desk
# app_include_icons = "lex/public/icons.svg"

# Home Pages
# ----------

get_website_user_home_page = "lex.portal_management.get_website_user_home_page"

# Website clients land in their native portal. Internal System Users retain Desk.
role_home_page = {
	"Lexocrates Client": "client-portal",
	"Lexocrates Client Administrator": "client-portal",
	"Lexocrates Partner General Counsel": "client-portal",
	"Lexocrates Legal User": "client-portal",
	"Lexocrates Operations User": "client-portal",
	"Lexocrates Finance User": "client-portal",
	"Lexocrates Procurement User": "client-portal",
	"Lexocrates Compliance User": "client-portal",
	"Lexocrates Read Only User": "client-portal",
	"Customer": "client-portal",
}

# Generators
# ----------

# automatically create page for each record of this doctype
# website_generators = ["Web Page"]

# Jinja
# ----------

# add methods and filters to jinja environment
# jinja = {
# 	"methods": "lex.utils.jinja_methods",
# 	"filters": "lex.utils.jinja_filters"
# }

# Installation
# ------------

before_install = "lex.install.ensure_lpo_roles"
before_migrate = "lex.install.ensure_lpo_roles"
after_install = "lex.install.after_install"
after_migrate = [
	"lex.install.ensure_lpo_roles",
	"lex.install.ensure_legal_document_upload_capacity",
	"lex.install.ensure_lexocrates_branding",
	"lex.client_schema.ensure_client_schema",
	"lex.security.ensure_controls",
	"lex.client_schema.migrate_contact_client_links",
	"lex.install.ensure_app_is_first",
	"lex.install.ensure_home_workspace_actions",
	"lex.install.ensure_lexpack_master_data",
	"lex.install.ensure_lexpack_catalog",
	"lex.install.ensure_lexocrates_email_templates",
	"lex.install.ensure_accounting_workspace_actions",
	"lex.install.ensure_account_creation_form_fields",
	"lex.install.ensure_default_chat_channels",
	"lex.install.migrate_legacy_chat_records",
	"lex.persona_workspaces.ensure_persona_roles",
	"lex.persona_workspaces.ensure_persona_workspaces",
	"lex.client_workspace.migrate_client_users_to_portal",
	"lex.ai_document_engine.ensure_default_ai_document_services",
	"lex.execution_policies.ensure_default_execution_policies",
	"lex.execution_policies.ensure_service_sop_versions",
	"lex.lex.doctype.lpo_ai_settings.lpo_ai_settings.ensure_ai_provider_registry",
	"lex.pdf_watermark.ensure_all_pdfs_private",
	"lex.audit_worm_chain.backfill_audit_hash_chain",
	"lex.lexocrates_chat_sync.backfill_matter_chat_channels",
	"lex.lex.doctype.master_service_level_agreement.master_service_level_agreement.ensure_print_format",
	"lex.email_reply_handler.backfill_missed_replies",
]

# Uninstallation
# ------------

# before_uninstall = "lex.uninstall.before_uninstall"
# after_uninstall = "lex.uninstall.after_uninstall"

# Integration Setup
# ------------------
# To set up dependencies/integrations with other apps
# Name of the app being installed is passed as an argument

# before_app_install = "lex.utils.before_app_install"
# after_app_install = "lex.utils.after_app_install"

# Integration Cleanup
# -------------------
# To clean up dependencies/integrations with other apps
# Name of the app being uninstalled is passed as an argument

# before_app_uninstall = "lex.utils.before_app_uninstall"
# after_app_uninstall = "lex.utils.after_app_uninstall"

# Desk Notifications
# ------------------
# See frappe.core.notifications.get_notification_config

# notification_config = "lex.notifications.get_notification_config"

# Permissions
# -----------
# Permissions evaluated in scripted ways

permission_query_conditions = {
	"LPO Matter": "lex.lex.doctype.lpo_matter.lpo_matter.get_permission_query_conditions",
	"LPO Job": "lex.lex.doctype.lpo_job.lpo_job.get_permission_query_conditions",
	"LPO QA Review": "lex.lex.doctype.lpo_qa_review.lpo_qa_review.get_permission_query_conditions",
	"LPO Compliance Log": "lex.lex.doctype.lpo_compliance_log.lpo_compliance_log.get_permission_query_conditions",
	"LPO Channel": "lex.lex.doctype.lpo_channel.lpo_channel.get_permission_query_conditions",
	"LPO Message": "lex.lex.doctype.lpo_message.lpo_message.get_permission_query_conditions",
	"Lexocrates Chat Channel": "lex.lex.doctype.lexocrates_chat_channel.lexocrates_chat_channel.get_permission_query_conditions",
	"Lexocrates Chat Message": "lex.lex.doctype.lexocrates_chat_message.lexocrates_chat_message.get_permission_query_conditions",
	"Lexocrates Portal User": "lex.lex.doctype.lexocrates_portal_user.lexocrates_portal_user.get_permission_query_conditions",
	"Lexocrates Client Department": "lex.lex.doctype.lexocrates_client_department.lexocrates_client_department.get_permission_query_conditions",
	"Lexocrates Portal Invitation": "lex.lex.doctype.lexocrates_portal_invitation.lexocrates_portal_invitation.get_permission_query_conditions",
	"Lexocrates Portal Audit Event": "lex.lex.doctype.lexocrates_portal_audit_event.lexocrates_portal_audit_event.get_permission_query_conditions",
	"Lexocrates Client Wallet": "lex.lex.doctype.lexocrates_client_wallet.lexocrates_client_wallet.get_permission_query_conditions",
	"Lexocrates Wallet Transaction": "lex.lex.doctype.lexocrates_wallet_transaction.lexocrates_wallet_transaction.get_permission_query_conditions",
	"LexPack Purchase": "lex.lex.doctype.lexpack_purchase.lexpack_purchase.get_permission_query_conditions",
	"Lexocrates Work Intake": "lex.lex.doctype.lexocrates_work_intake.lexocrates_work_intake.get_permission_query_conditions",
	"LPO AI Document Export": "lex.lex.doctype.lpo_ai_document_export.lpo_ai_document_export.get_permission_query_conditions",
	"Master Service Level Agreement": "lex.lex.doctype.master_service_level_agreement.master_service_level_agreement.get_permission_query_conditions",
	"LPO Assignment Confirmation": "lex.lex.doctype.lpo_assignment_confirmation.lpo_assignment_confirmation.get_permission_query_conditions",
	"LPO Assignment Scope Change": "lex.lex.doctype.lpo_assignment_scope_change.lpo_assignment_scope_change.get_permission_query_conditions",
	"LPO Correction Request": "lex.lex.doctype.lpo_correction_request.lpo_correction_request.get_permission_query_conditions",
	"LPO Service Escalation": "lex.lex.doctype.lpo_service_escalation.lpo_service_escalation.get_permission_query_conditions",
}

has_permission = {
	"LPO Matter": "lex.lex.doctype.lpo_matter.lpo_matter.has_permission",
	"LPO Job": "lex.lex.doctype.lpo_job.lpo_job.has_permission",
	"LPO QA Review": "lex.lex.doctype.lpo_qa_review.lpo_qa_review.has_permission",
	"LPO Compliance Log": "lex.lex.doctype.lpo_compliance_log.lpo_compliance_log.has_permission",
	"LPO Channel": "lex.lex.doctype.lpo_channel.lpo_channel.has_permission",
	"LPO Message": "lex.lex.doctype.lpo_message.lpo_message.has_permission",
	"Lexocrates Chat Channel": "lex.lex.doctype.lexocrates_chat_channel.lexocrates_chat_channel.has_permission",
	"Lexocrates Chat Message": "lex.lex.doctype.lexocrates_chat_message.lexocrates_chat_message.has_permission",
	"Lexocrates Portal User": "lex.lex.doctype.lexocrates_portal_user.lexocrates_portal_user.has_permission",
	"Lexocrates Client Department": "lex.lex.doctype.lexocrates_client_department.lexocrates_client_department.has_permission",
	"Lexocrates Portal Invitation": "lex.lex.doctype.lexocrates_portal_invitation.lexocrates_portal_invitation.has_permission",
	"Lexocrates Portal Audit Event": "lex.lex.doctype.lexocrates_portal_audit_event.lexocrates_portal_audit_event.has_permission",
	"Lexocrates Client Wallet": "lex.lex.doctype.lexocrates_client_wallet.lexocrates_client_wallet.has_permission",
	"Lexocrates Wallet Transaction": "lex.lex.doctype.lexocrates_wallet_transaction.lexocrates_wallet_transaction.has_permission",
	"LexPack Purchase": "lex.lex.doctype.lexpack_purchase.lexpack_purchase.has_permission",
	"Lexocrates Work Intake": "lex.lex.doctype.lexocrates_work_intake.lexocrates_work_intake.has_permission",
	"LPO AI Document Export": "lex.lex.doctype.lpo_ai_document_export.lpo_ai_document_export.has_permission",
	"Master Service Level Agreement": "lex.lex.doctype.master_service_level_agreement.master_service_level_agreement.has_permission",
	"LPO Assignment Confirmation": "lex.lex.doctype.lpo_assignment_confirmation.lpo_assignment_confirmation.has_permission",
	"LPO Assignment Scope Change": "lex.lex.doctype.lpo_assignment_scope_change.lpo_assignment_scope_change.has_permission",
	"LPO Correction Request": "lex.lex.doctype.lpo_correction_request.lpo_correction_request.has_permission",
	"LPO Service Escalation": "lex.lex.doctype.lpo_service_escalation.lpo_service_escalation.has_permission",
}

# DocType Class
# ---------------
# Override standard doctype classes

# override_doctype_class = {
# 	"ToDo": "custom_app.overrides.CustomToDo"
# }

# Document Events
# ---------------
# Hook on document methods and events

validate_file_content = ["lex.file_quarantine.check_upload"]
require_private_file = ["lex.file_quarantine.require_private"]
validate_attachment_source = ["lex.file_quarantine.validate_attachment_source"]

doc_events = {
	"Customer": {"validate": "lex.security.protect_client_mfa"},
	"Lexocrates Portal User": {"validate": "lex.security.protect_client_mfa"},
	"File": {
		"before_validate": [
			"lex.pdf_watermark.enforce_pdf_private_storage",
			"lex.document_policy.block_matter_attachment",
			"lex.file_quarantine.protect_file",
		],
		"after_insert": "lex.file_quarantine.audit_file",
	},
	"User": {
		"on_update": "lex.portal_audit.sync_portal_user_security",
	},
	"Email Campaign": {
		"validate": "lex.email_campaign_scheduler.validate_send_from_permission",
		"on_trash": "lex.email_campaign_scheduler.delete_dispatch_records",
	},
	"Campaign": {
		"on_trash": "lex.email_campaign_scheduler.delete_dispatch_records_for_campaign",
	},
	"Communication": {
		"after_insert": [
			"lex.email_reply_handler.link_incoming_reply",
			"lex.lead_reply_notifications.notify_sales_of_lead_reply",
		],
	},
	"LPO Job": {
		"after_insert": "lex.chat_automation.notify_lpo_job_created",
		"on_update": "lex.chat_automation.notify_lpo_job_updated",
	},
	"LPO QA Review": {
		"after_insert": "lex.chat_automation.notify_qa_failure",
		"on_update": "lex.chat_automation.notify_qa_failure",
	},
	"LPO Assignment Confirmation": {
		"after_insert": "lex.sla_notifications.notify_confirmation_ready",
		"on_update": "lex.sla_notifications.notify_confirmation_decision",
	},
	"LPO Assignment Scope Change": {
		"after_insert": "lex.sla_notifications.notify_scope_change_proposed",
		"on_update": "lex.sla_notifications.notify_scope_change_decision",
	},
	"LPO Correction Request": {
		"after_insert": "lex.sla_notifications.notify_correction_received",
	},
	"LPO Service Escalation": {
		"after_insert": "lex.sla_notifications.notify_escalation_created",
	},
	"LPO Compliance Log": {
		"after_insert": "lex.chat_automation.notify_compliance_action",
	},
	"AI Job Request": {
		"after_insert": "lex.chat_automation.notify_ai_job_request_created",
	},
	"LPO AI Job Request": {
		"after_insert": "lex.chat_automation.notify_ai_job_request_created",
	},
	"Notification Log": {
		"after_insert": "lex.mattermost_notifications.enqueue_forward_to_mattermost",
	},
}

mandatory_two_factor = ["lex.access_security.mandatory_two_factor"]
auth_hooks = ["lex.access_security.validate_request"]
revalidate_realtime_sessions = True
on_login = ["lex.portal_management.validate_login_surface", "lex.access_security.validate_sign_in"]
on_session_creation = ["lex.access_security.record_factor", "lex.portal_audit.audit_login"]
on_logout = "lex.portal_audit.audit_logout"

# Scheduled Tasks
# ---------------

scheduler_events = {
	"hourly_long": ["lex.security_monitor.run_scheduled_checks"],
	"hourly": [
		"lex.chat_automation.publish_sla_breaches",
		"lex.tasks.expire_portal_security_states",
		"lex.security.alert_incident_owners",
		"lex.work_intake.reconcile_funded_intakes",
		"lex.file_quarantine.rescan_unavailable_files",
		"lex.sla_engine.publish_assignment_sla_warnings",
		"lex.sla_engine.auto_escalate_overdue_assignments",
		"lex.sla_engine.retry_pending_sla_starts",
	],
	"cron": {
		"* * * * *": [
			"lex.email_campaign_scheduler.process_due_email_campaigns",
			"lex.lex.doctype.lexocrates_chat_presence.lexocrates_chat_presence.mark_stale_presences_offline",
		],
		# 03:30 UTC = 09:00 IST (container clock runs UTC; site timezone is Asia/Kolkata).
		"30 3 * * *": [
			"lex.mattermost_notifications.post_daily_digest",
		],
		# 05:00 UTC = 10:30 IST.
		"0 5 * * *": [
			"lex.google_search_console.sync_search_analytics",
		],
	},
	"daily": [
		"lex.lexpack.recalculate_all_lexpack_tiers",
		"lex.work_intake.monitor_pending_service_sop_information",
		"lex.service_sop.monitor_service_sop_controls",
	],
}

# Testing
# -------

# before_tests = "lex.install.before_tests"

# Overriding Methods
# ------------------------------
override_whitelisted_methods = {
	# Prevent Frappe's generic download endpoint from returning an unmarked PDF.
	# Non-PDF downloads preserve the framework's normal response behavior.
	"frappe.core.api.file.zip_files": "lex.pdf_watermark.secure_archive",
	"frappe.handler.download_file": "lex.pdf_watermark.secure_download_file",
	"frappe.utils.file_manager.download_file": "lex.pdf_watermark.secure_download_file",
	"frappe.core.doctype.file.file.download_file": "lex.pdf_watermark.secure_download_file",
	# Send the magic-link login email through the Lexocrates branded template
	# instead of Frappe's generic default email frame.
	"frappe.www.login.send_login_link": "lex.auth_overrides.send_login_link",
}
#
# each overriding function accepts a `data` argument;
# generated from the base implementation of the doctype dashboard,
# along with any modifications made in other Frappe apps
# override_doctype_dashboards = {
# 	"Task": "lex.task.get_dashboard_data"
# }

# exempt linked doctypes from being automatically cancelled
#
# auto_cancel_exempted_doctypes = ["Auto Repeat"]

# Ignore links to specified DocTypes when deleting documents
# -----------------------------------------------------------

# ignore_links_on_delete = ["Communication", "ToDo"]

# Request Events
# ----------------
before_request = ["lex.pdf_watermark.install_private_pdf_download_guard"]
after_request = [
	"lex.mfa_enrollment.prevent_enrollment_response_caching",
	"lex.pdf_watermark.watermark_system_user_pdf_response",
]

# Job Events
# ----------
# before_job = ["lex.utils.before_job"]
# after_job = ["lex.utils.after_job"]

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
# 	"lex.auth.validate"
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
