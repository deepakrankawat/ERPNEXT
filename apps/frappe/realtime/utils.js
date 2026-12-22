const request = require("superagent");
const cookie = require("cookie");
const { get_conf } = require("../node_utils");
const conf = get_conf();

function get_url(socket, path) {
	if (!path) {
		path = "";
	}
	const web_port = conf.webserver_port || 8000;
	return `http://127.0.0.1:${web_port}${path}`;
}

// Authenticates a partial request created using superagent
function frappe_request(path, socket) {
	const site_name = socket.site_name || socket.nsp?.name?.replace(/^\//, "") || "";
	const partial_req = request
		.get(get_url(socket, path))
		.set("Host", site_name || socket.request.headers.host || "")
		.set("X-Frappe-Site-Name", site_name || "");

	// The application validates the proxy key and certificate before granting device access.
	for (const header of ["x-lex-device-key", "x-lex-device-cert"]) {
		const value = socket.request.headers[header];
		if (typeof value === "string" && value) partial_req.set(header, value);
	}

	if (socket.authorization_header) {
		return partial_req.set("Authorization", socket.authorization_header);
	} else if (socket.sid) {
		const cookies = cookie.parse(socket.request.headers.cookie || "");
		const proof = cookies["__Host-lex_hardware"];
		const session_cookie = "sid=" + encodeURIComponent(socket.sid);
		const hardware_cookie = typeof proof === "string" && /^[0-9a-f]{64}$/.test(proof)
			? "; __Host-lex_hardware=" + proof
			: "";
		return partial_req.set("Cookie", session_cookie + hardware_cookie);
	}
	return partial_req;
}

module.exports = {
	get_url,
	frappe_request,
};
