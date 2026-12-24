frappe.ui.form.on("Lex Staff Clearance", {
	setup(frm) {
		frm.set_query("staff_user", () => ({ filters: { user_type: "System User", enabled: 1 } }));
	},
	async staff_user(frm) {
		if (!frm.is_new()) return;
		const staff_user = frm.doc.staff_user;
		const employee = staff_user
			? await frappe.xcall("lex.security.get_clearance_employee", { staff_user })
			: null;
		if (frm.doc.staff_user === staff_user) frm.set_value("employee", employee || "");
	},
});
