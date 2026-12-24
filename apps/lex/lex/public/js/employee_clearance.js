frappe.ui.form.on("Employee", {
	refresh(frm) {
		if (frm.is_new() || !frm.doc.user_id) return;
		const reviewer = frappe.session.user === "Administrator"
			|| frappe.user.has_role(["System Manager", "Lexocrates Compliance Officer"]);
		if (!reviewer) return;

		frm.add_custom_button(__("Staff Clearance"), async () => {
			const { message } = await frappe.db.get_value(
				"Lex Staff Clearance", { staff_user: frm.doc.user_id }, "name"
			);
			if (message?.name) {
				frappe.set_route("Form", "Lex Staff Clearance", message.name);
			} else if (frm.doc.status === "Active") {
				frappe.new_doc("Lex Staff Clearance", { employee: frm.doc.name, staff_user: frm.doc.user_id });
			} else {
				frappe.msgprint(__("An active Employee is required for a new staff clearance."));
			}
		}, __("Security & Compliance"));
	},
});
