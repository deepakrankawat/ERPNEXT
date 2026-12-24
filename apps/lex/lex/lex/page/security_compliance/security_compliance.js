frappe.pages["security-compliance"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: __("Security & Compliance"), single_column: true });
	const root = $('<div class="lex-security"></div>').appendTo(page.main);
	const esc = value => frappe.utils.escape_html(String(value ?? ""));
	let selected = "P0";
	let data;

	page.set_primary_action(__("Report incident"), () => frappe.new_doc("Lex Security Incident"), "add");
	page.set_secondary_action(__("Refresh"), refresh, "refresh");
	if (frappe.session.user === "Administrator" || frappe.user.has_role("System Manager")) {
		page.add_inner_button(__("Setup MFA"), () => setup_authenticator(false));
		page.add_inner_button(__("Change MFA"), () => setup_authenticator(true));
	}
	page.add_menu_item(__("Verify audit history"), async () => {
		const result = await frappe.xcall("lex.audit_worm_chain.verify_audit_trail_integrity");
		frappe.msgprint({
			title: result.verified ? __("Audit history matches") : __("Review required"),
			indicator: result.verified ? "green" : "red",
			message: __("{0} events checked · {1} discrepancies", [result.total_events_checked, result.tampered_events_count]),
		});
	});
	const lists = {
		"AI approvals": "Lex AI Approval", "Staff clearance": "Lex Staff Clearance",
		"Approved devices": "Lex Approved Device", "Incident register": "Lex Security Incident",
		"Audit history": "Lexocrates Portal Audit Event", "All controls": "Lex Security Control",
	};
	function setup_authenticator(rotate) {
		let closed = false;
		const dialog = new frappe.ui.Dialog({
			title: rotate ? __("Change MFA") : __("Setup MFA"),
			fields: [{
				fieldname: "user", label: __("User"), fieldtype: "Link", options: "User", reqd: 1,
				get_query: () => ({
					filters: {
						enabled: 1,
						user_type: ["in", ["Website User", "System User"]],
						name: ["not in", ["Guest", "Administrator", frappe.session.user]],
					},
				}),
			}],
			primary_action_label: __("Generate QR code"),
			primary_action: async ({user}) => {
				const button = dialog.get_primary_btn().prop("disabled", true);
				try {
					const method = rotate ? "lex.mfa_enrollment.begin_rotation" : "lex.mfa_enrollment.begin";
					const setup = await frappe.xcall(method, {user});
					if (closed) {
						await cancel_enrollment(user, setup.enrollment_token);
						return;
					}
					dialog.hide();
					show_enrollment(user, setup, rotate);
				} finally {
					button.prop("disabled", false);
				}
			},
		});
		dialog.onhide = () => { closed = true; };
		dialog.show();
	}

	function cancel_enrollment(user, enrollment_token) {
		return frappe.xcall("lex.mfa_enrollment.cancel", {user, enrollment_token}).catch(() => {});
	}

	function show_enrollment(user, setup, rotate) {
		let completed = false;
		let expired = false;
		let timer;
		const enrollment_token = setup.enrollment_token;
		const ends_at = Date.now() + setup.expires_in * 1000;
		const dialog = new frappe.ui.Dialog({
			title: rotate ? __("Change authenticator") : __("Enroll authenticator"),
			fields: [
				{fieldname: "qr", fieldtype: "HTML"},
				{fieldname: "otp_token", label: __("6-digit authenticator code"), fieldtype: "Data", reqd: 1},
			],
			primary_action_label: rotate ? __("Verify and replace MFA") : __("Verify and activate MFA"),
			primary_action: async ({otp_token}) => {
				if (expired) return;
				const button = dialog.get_primary_btn().prop("disabled", true);
				try {
					const result = await frappe.xcall("lex.mfa_enrollment.verify", {
						user, enrollment_token, otp_token: otp_token.trim(),
					});
					if (result.verified) {
						completed = true;
						dialog.hide();
						frappe.show_alert({message: rotate ? __("Authenticator changed. The previous authenticator is no longer valid.") : __("Authenticator enrolled. MFA is now required."), indicator: "green"});
					}
				} finally {
					dialog.set_value("otp_token", "");
					button.prop("disabled", expired || completed);
				}
			},
		});
		const area = dialog.fields_dict.qr.$wrapper;
		$("<p>").append($("<strong>").text(user)).appendTo(area);
		$("<p>").text(__("With the user present, scan this QR code in their authenticator app. Enter a code from that app to finish. No email is sent. Keep the QR code private.")).appendTo(area);
		if (rotate) {
			$("<p>").text(__("The current authenticator remains active until the new code is verified. Successful replacement revokes the user's earlier sessions.")).appendTo(area);
		}
		const qr = $("<img>", {alt: __("Private authenticator QR code"), width: 240, height: 240})
			.attr("src", "data:image/png;base64," + setup.qr_png)
			.css({display: "block", margin: "12px auto"}).appendTo(area);
		setup.qr_png = null;
		const countdown = $("<p>", {class: "text-muted text-center", "aria-live": "polite"}).appendTo(area);
		dialog.fields_dict.otp_token.$input.attr({inputmode: "numeric", autocomplete: "one-time-code", maxlength: 6});
		function update_countdown() {
			const seconds = Math.max(0, Math.ceil((ends_at - Date.now()) / 1000));
			countdown.text(seconds ? __("QR expires in {0} seconds", [seconds]) : __("QR expired. Close this window and start again."));
			if (!seconds) {
				expired = true;
				qr.removeAttr("src").remove();
				dialog.set_value("otp_token", "");
				dialog.get_primary_btn().prop("disabled", true);
				clearInterval(timer);
				cancel_enrollment(user, enrollment_token);
			}
		}
		dialog.onhide = () => {
			clearInterval(timer);
			qr.removeAttr("src").remove();
			dialog.set_value("otp_token", "");
			if (!completed && !expired) cancel_enrollment(user, enrollment_token);
		};
		dialog.show();
		update_countdown();
		timer = setInterval(update_countdown, 1000);
	}

	function render() {
		const open = data.controls.filter(row => row.status !== "Verified");
		const urgent = data.incidents.filter(row => row.overdue).length;
		const metrics = [
			["P0 controls to review", open.filter(row => row.priority === "P0").length],
			["Open incidents", data.incidents.length], ["Overdue notices", urgent],
			["Blocked or unavailable scans", data.blocked], ["Current AI approvals", data.approvals],
			["Staff hardware pilot accounts", data.hardware_pilot_count || 0],
			["Staff clearance pilot accounts", data.clearance_pilot_count || 0],
		];
		const flags = [
			["Staff MFA", data.staff_mfa], ["MFA for all clients", data.client_mfa], ["Staff clearance", data.clearance],
			["Device checks", data.devices], ["Hardware required for all staff", data.hardware_devices], ["ClamAV executable", data.scanner_installed],
		];
		const rows = data.controls.filter(row => row.priority === selected || selected === "All");
		root.html(`
			<div class="ls-links">${Object.keys(lists).map(label => `<button class="btn btn-default btn-sm" data-list="${label}">${esc(__(label))}</button>`).join("")}</div>
			<div class="ls-metrics">${metrics.map(([label, n]) => `<div><strong>${n}</strong>${esc(__(label))}</div>`).join("")}</div>
			<div class="ls-flags">${flags.map(([label, active]) => `<span class="indicator-pill ${active ? "blue" : "orange"}">${esc(__(label))} · ${active ? __("On") : __("Off")}</span>`).join("")}</div>
			<p class="text-muted">${__("Settings show configuration only. Verify operating results separately and link the evidence below.")}</p>
			${data.incidents.length ? `<h4>${__("Incident deadlines")}</h4>` + data.incidents.map(row => `
				<button data-incident="${esc(row.name)}" class="ls-row">
					<b>${esc(row.summary)}</b><span>${esc(row.incident_lead)}</span>
					<span class="${row.overdue ? "text-danger" : ""}">${row.notified_at ? __("Notified") : esc(frappe.datetime.str_to_user(row.notify_by))}</span>
				</button>`).join("") : ""}
			<h4>${__("Automated checks")}</h4>
			${data.checks.map(row => `
				<button class="ls-row" data-check="${esc(row.name)}" ${row.checked_at ? "" : "disabled"}>
					<span><b>${esc(__(row.name))}</b><small>${esc(row.detail)}</small></span>
					<span>${row.checked_at ? esc(frappe.datetime.str_to_user(row.checked_at)) : ""}</span>
					<span><span class="indicator-pill ${row.status === "Passed" ? "green" : row.status === "Failed" ? "red" : "orange"}">${esc(__(row.status))}</span></span>
				</button>`).join("")}
			<div class="ls-toolbar"><h4>${__("Control reviews")}</h4><div class="btn-group">
				${["P0", "P1", "P2", "All"].map(value => `<button data-priority="${value}" class="btn btn-sm btn-${value === selected ? "primary" : "default"}">${esc(__(value))}</button>`).join("")}
			</div></div>
			${rows.map(row => `<button class="ls-row" data-control="${esc(row.name)}">
				<span><b>${esc(row.priority)} · ${esc(row.name)}</b><small>${esc(row.requirement)}</small></span>
				<span>${esc(row.assigned_to || __("Unassigned"))}<small>${row.review_due ? __("Review by {0}", [esc(frappe.datetime.str_to_user(row.review_due))]) : ""}</small></span>
				<span><span class="indicator-pill ${row.status === "Verified" ? "green" : ["Failed", "Expired"].includes(row.status) ? "red" : "orange"}">${esc(__(row.status))}</span></span>
			</button>`).join("")}
		`);
	}
	async function refresh() {
		data = await frappe.xcall("lex.security.overview");
		render();
	}
	root.on("click", "[data-priority]", function () { selected = this.dataset.priority; render(); });
	root.on("click", "[data-list]", function () { frappe.set_route("List", lists[this.dataset.list]); });
	root.on("click", "[data-check]", function () { frappe.set_route("Form", "Lex Security Check", this.dataset.check); });
	root.on("click", "[data-control]", function () { frappe.set_route("Form", "Lex Security Control", this.dataset.control); });
	root.on("click", "[data-incident]", function () { frappe.set_route("Form", "Lex Security Incident", this.dataset.incident); });
	$(wrapper).on("show", refresh);
};
