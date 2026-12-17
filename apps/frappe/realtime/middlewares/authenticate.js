const cookie = require("cookie");
const { frappe_request } = require("../utils");

const { get_conf } = require("../../node_utils");
const conf = get_conf();

function authenticate_with_frappe(socket, next) {
	let namespace = socket.nsp.name;
	namespace = namespace.slice(1, namespace.length); // remove leading `/`

	let site_name = get_site_name(socket);
	if (namespace && site_name && namespace !== site_name) {
		next(new Error("Invalid namespace"));
		return;
	}

	const host_name = get_hostname(socket.request.headers.host);
	const origin_name = get_hostname(socket.request.headers.origin);
	if (origin_name && host_name && origin_name !== host_name && host_name !== "127.0.0.1" && host_name !== "localhost") {
		next(new Error("Invalid origin"));
		return;
	}

	if (!socket.request.headers.cookie && !socket.request.headers.authorization) {
		next(
			new Error(
				"Missing cookie and authorization header. Either one needed for authentication."
			)
		);
		return;
	}

	let cookies = cookie.parse(socket.request.headers.cookie || "");
	let authorization_header = socket.request.headers.authorization;

	if (!cookies.sid && !authorization_header) {
		next(new Error("No authentication method used. Use cookie or authorization header."));
		return;
	}

	socket.sid = cookies.sid;
	socket.authorization_header = authorization_header;
	socket.site_name = site_name;
	user_info(socket)
		.then(({ user, user_type, revalidate }) => {
			socket.user = user;
			socket.user_type = user_type;
			if (revalidate && user !== "Guest") monitor_access(socket);
			next();
		})
		.catch(() => next(new Error("Unauthorized")));
}

async function user_info(socket) {
	const res = await frappe_request("/api/method/frappe.realtime.get_user_info", socket)
		.timeout({ response: 10000, deadline: 15000 });
	return res.body.message;
}

function monitor_access(socket) {
	let timer;
	async function recheck() {
		try {
			const current = await user_info(socket);
			if (current.user === socket.user && current.user_type === socket.user_type && socket.connected) {
				timer = setTimeout(recheck, 60000);
				return;
			}
		} catch {
			// Close a connection whose current authorization cannot be confirmed.
		}
		socket.disconnect();
	}
	socket.once("disconnect", () => clearTimeout(timer));
	timer = setTimeout(recheck, 60000);
}

function get_site_name(socket) {
	if (socket.site_name) {
		return socket.site_name;
	} else if (socket.request.headers["x-frappe-site-name"]) {
		socket.site_name = get_hostname(socket.request.headers["x-frappe-site-name"]);
	} else if (socket.request.headers.origin && get_hostname(socket.request.headers.origin) !== "localhost" && get_hostname(socket.request.headers.origin) !== "127.0.0.1") {
		socket.site_name = get_hostname(socket.request.headers.origin);
	} else if (
		conf.default_site &&
		["localhost", "127.0.0.1"].indexOf(get_hostname(socket.request.headers.host)) !== -1
	) {
		socket.site_name = conf.default_site;
	} else if (socket.request.headers.origin) {
		socket.site_name = get_hostname(socket.request.headers.origin);
	} else {
		socket.site_name = get_hostname(socket.request.headers.host);
	}
	return socket.site_name;
}

function get_hostname(url) {
	if (!url) return undefined;
	if (url.indexOf("://") > -1) {
		url = url.split("/")[2];
	}
	return url.match(/:/g) ? url.slice(0, url.indexOf(":")) : url;
}

module.exports = authenticate_with_frappe;
