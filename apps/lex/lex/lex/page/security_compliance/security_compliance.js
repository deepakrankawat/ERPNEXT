frappe.pages["security-compliance"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: __("Security & Compliance"), single_column: true });
	const root = $('<div class="lex-security"></div>').appendTo(page.main);
	const esc = value => frappe.utils.escape_html(String(value ?? ""));
	let selected = "P0";
	let data;

	page.set_primary_action(__("Report incident"), () => frappe.new_doc("Lex Security Incident"), "add");
	page.set_secondary_action(__("Refresh"), refresh, "refresh");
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
	function render() {
		const open = data.controls.filter(row => row.status !== "Verified");
		const urgent = data.incidents.filter(row => row.overdue).length;
		const metrics = [
			["P0 controls to review", open.filter(row => row.priority === "P0").length],
			["Open incidents", data.incidents.length], ["Overdue notices", urgent],
			["Blocked or unavailable scans", data.blocked], ["Current AI approvals", data.approvals],
		];
		const flags = [
			["Staff MFA", data.staff_mfa], ["MFA for all clients", data.client_mfa], ["Staff clearance", data.clearance],
			["Device checks", data.devices], ["ClamAV executable", data.scanner_installed],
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
