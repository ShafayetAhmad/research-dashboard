import { h, card, notConnected, stat } from "./lib.js";

// Alert thresholds: a value at or above the limit is shown red, from 85 % of the limit amber.
const LIMITS = { cpu: 85, temp: 85, mem: 90, disk: 85, batteryMinOnMains: 40 };
const lvl = (v, limit) => (v == null ? "" : v >= limit ? "bad" : v >= limit * 0.85 ? "warn" : "");
const fmtUptime = (s) => { const d = Math.floor(s / 86400), hh = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60); return d ? `${d}d ${hh}h` : `${hh}h ${m}m`; };

export function hostAlerts(d) {
  const out = [];
  if (d.cpu_pct != null && d.cpu_pct > LIMITS.cpu) out.push(`CPU ${d.cpu_pct}%`);
  if (d.cpu_temp_c != null && d.cpu_temp_c > LIMITS.temp) out.push(`CPU temp ${d.cpu_temp_c} °C`);
  if (d.mem?.used_pct > LIMITS.mem) out.push(`RAM ${d.mem.used_pct}%`);
  if (d.disk?.used_pct > LIMITS.disk) out.push(`Disk ${d.disk.used_pct}%`);
  if (d.ac_online && d.battery?.percent != null && d.battery.percent < LIMITS.batteryMinOnMains && d.battery.status !== "Charging") out.push(`Battery ${d.battery.percent}% on mains`);
  return out;
}

export function hostStats(d, full) {
  const bat = d.battery;
  const nodes = [
    stat("CPU", d.cpu_pct, "%", d.cpu_pct, lvl(d.cpu_pct, LIMITS.cpu)),
    stat("CPU temp", d.cpu_temp_c, "°C", d.cpu_temp_c, lvl(d.cpu_temp_c, LIMITS.temp)),
    stat("RAM", d.mem?.used_pct, "%", d.mem?.used_pct, lvl(d.mem?.used_pct, LIMITS.mem)),
    stat("Disk /", d.disk?.used_pct, "%", d.disk?.used_pct, lvl(d.disk?.used_pct, LIMITS.disk)),
  ];
  if (full) {
    nodes.push(
      stat("RAM available", d.mem ? (d.mem.available_mb / 1024).toFixed(1) : null, "GiB"),
      stat("Load (1/5/15 min)", d.load?.join(" / ")),
      stat("Uptime", d.uptime_s != null ? fmtUptime(d.uptime_s) : null),
      stat("Network", d.net ? `↓${d.net.rx_kbps} ↑${d.net.tx_kbps}` : null, "kb/s"),
      stat("Battery", bat?.percent, "%", bat?.percent, d.ac_online && bat?.percent < LIMITS.batteryMinOnMains ? "warn" : ""),
      stat("Battery state", bat ? `${bat.status}${d.ac_online ? ", mains" : ""}` : null),
      stat("Battery health", bat?.health_pct, "%"),
      stat("Charge cycles", bat?.cycles),
    );
  }
  return h("div", full ? "grid2" : "grid4", null, nodes);
}

export function hostCard(src, full) {
  const a = hostAlerts(src.data);
  const alert = a.length ? h("div", "empty", null, [h("strong", null, "Warning: "), document.createTextNode(a.join(", "))]) : null;
  return card(full ? "Host" : "Server", src, [alert, hostStats(src.data, full)]);
}

export function pageServer(d) {
  const host = d.sources.host;
  return [
    host?.data ? hostCard(host, true) : notConnected("Host", "Host metrics have not arrived yet."),
  ];
}
