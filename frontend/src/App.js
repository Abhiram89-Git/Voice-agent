import React, { useState, useEffect, useCallback } from "react";
import axios from "axios";
import {
  LineChart, Line, XAxis, YAxis, CartesianGrid, Tooltip,
  ResponsiveContainer, BarChart, Bar, Legend
} from "recharts";

const API = process.env.REACT_APP_API_URL || "http://localhost:8000";

// ── Colour tokens ──────────────────────────────────────────────────────────
const C = {
  bg: "#0a0f1e",
  surface: "#111827",
  border: "#1e2d45",
  accent: "#00d4ff",
  accentDim: "#0099bb",
  green: "#00e676",
  amber: "#ffab40",
  red: "#ff5252",
  text: "#e2e8f0",
  muted: "#64748b",
};

const style = {
  app: {
    background: C.bg, minHeight: "100vh", color: C.text,
    fontFamily: "'DM Mono', 'Fira Code', monospace", padding: "0",
  },
  header: {
    background: C.surface, borderBottom: `1px solid ${C.border}`,
    padding: "16px 32px", display: "flex", alignItems: "center",
    justifyContent: "space-between",
  },
  logo: { color: C.accent, fontSize: "20px", fontWeight: 700, letterSpacing: "0.05em" },
  badge: {
    background: `${C.green}22`, color: C.green, border: `1px solid ${C.green}44`,
    borderRadius: "20px", padding: "3px 12px", fontSize: "12px",
  },
  grid: {
    display: "grid", gridTemplateColumns: "repeat(4, 1fr)", gap: "16px",
    padding: "24px 32px 0",
  },
  card: {
    background: C.surface, border: `1px solid ${C.border}`,
    borderRadius: "10px", padding: "20px",
  },
  statLabel: { color: C.muted, fontSize: "11px", letterSpacing: "0.1em", textTransform: "uppercase" },
  statValue: { fontSize: "32px", fontWeight: 700, marginTop: "6px" },
  section: { padding: "24px 32px" },
  sectionTitle: {
    fontSize: "13px", letterSpacing: "0.12em", textTransform: "uppercase",
    color: C.muted, marginBottom: "16px", borderBottom: `1px solid ${C.border}`,
    paddingBottom: "8px",
  },
  table: { width: "100%", borderCollapse: "collapse" },
  th: {
    fontSize: "11px", letterSpacing: "0.08em", textTransform: "uppercase",
    color: C.muted, padding: "8px 12px", textAlign: "left",
    borderBottom: `1px solid ${C.border}`,
  },
  td: { padding: "10px 12px", borderBottom: `1px solid ${C.border}22`, fontSize: "13px" },
  pill: (color) => ({
    background: `${color}22`, color, border: `1px solid ${color}44`,
    borderRadius: "20px", padding: "2px 10px", fontSize: "11px", fontWeight: 600,
  }),
  form: {
    display: "grid", gridTemplateColumns: "1fr 1fr 1fr auto", gap: "12px",
    alignItems: "end", marginBottom: "24px",
  },
  input: {
    background: "#0d1526", border: `1px solid ${C.border}`, borderRadius: "6px",
    color: C.text, padding: "9px 12px", fontSize: "13px", width: "100%",
    outline: "none",
  },
  btn: (color = C.accent) => ({
    background: `${color}22`, color, border: `1px solid ${color}44`,
    borderRadius: "6px", padding: "9px 18px", cursor: "pointer",
    fontSize: "13px", fontWeight: 600, whiteSpace: "nowrap",
  }),
  twoCol: {
    display: "grid", gridTemplateColumns: "1fr 1fr", gap: "24px", padding: "0 32px 24px",
  },
  latBar: {
    display: "flex", alignItems: "center", gap: "8px", marginBottom: "8px",
  },
  latLabel: { width: "60px", fontSize: "12px", color: C.muted },
  latTrack: { flex: 1, height: "6px", background: C.border, borderRadius: "3px" },
  chartWrap: { background: C.surface, border: `1px solid ${C.border}`, borderRadius: "10px", padding: "20px" },
};

// ── Helpers ────────────────────────────────────────────────────────────────

const statusColor = (s) => ({
  scheduled: C.accent, confirmed: C.green, cancelled: C.red,
  rescheduled: C.amber, completed: C.muted, no_show: C.amber,
}[s] || C.muted);

const langFlag = { en: "🇬🇧", hi: "🇮🇳", ta: "🇮🇳" };

// ── Components ─────────────────────────────────────────────────────────────

function StatCard({ label, value, color = C.accent, suffix = "" }) {
  return (
    <div style={style.card}>
      <div style={style.statLabel}>{label}</div>
      <div style={{ ...style.statValue, color }}>{value}{suffix}</div>
    </div>
  );
}

function LatencyBar({ label, value, max = 450, color = C.accent }) {
  const pct = Math.min((value / max) * 100, 100);
  return (
    <div style={style.latBar}>
      <div style={style.latLabel}>{label}</div>
      <div style={style.latTrack}>
        <div style={{ height: "100%", width: `${pct}%`, background: color, borderRadius: "3px", transition: "width 0.5s" }} />
      </div>
      <div style={{ fontSize: "12px", color, minWidth: "52px", textAlign: "right" }}>{value}ms</div>
    </div>
  );
}

// ── Mock data generators (replace with real API calls) ─────────────────────

const mockStats = () => ({
  total_calls: 1248,
  active_sessions: 3,
  bookings_today: 47,
  avg_e2e_ms: 387,
});

const mockLatency = () => ({
  stt: 148, llm: 192, tts: 47, e2e: 387,
});

const mockTrend = () =>
  Array.from({ length: 12 }, (_, i) => ({
    hour: `${String(i * 2).padStart(2, "0")}:00`,
    calls: Math.floor(Math.random() * 40 + 5),
    bookings: Math.floor(Math.random() * 25 + 2),
    e2e_ms: Math.floor(Math.random() * 80 + 330),
  }));

const mockAppointments = () =>
  Array.from({ length: 8 }, (_, i) => ({
    id: `appt-${i}`,
    patient: ["Priya Sharma", "Ravi Kumar", "Aisha Nair", "Vijay Menon"][i % 4],
    doctor: ["Dr. Mehta (Cardio)", "Dr. Rao (Derma)", "Dr. Iyer (GP)"][i % 3],
    scheduled_at: new Date(Date.now() + (i + 1) * 3600 * 1000 * 4).toISOString(),
    status: ["scheduled", "confirmed", "cancelled", "rescheduled"][i % 4],
    lang: ["en", "hi", "ta"][i % 3],
  }));

const mockCampaigns = () =>
  Array.from({ length: 5 }, (_, i) => ({
    id: `job-${i}`,
    patient: ["Mohan Das", "Lakshmi S.", "Arjun Pillai", "Neha Gupta", "Suresh B."][i],
    type: ["reminder", "follow_up", "rescheduling"][i % 3],
    status: ["pending", "in_progress", "completed", "failed"][i % 4],
    scheduled_at: new Date(Date.now() + i * 1800 * 1000).toISOString(),
  }));

// ── Patient registration form ──────────────────────────────────────────────

function PatientForm({ onCreated }) {
  const [form, setForm] = useState({ phone_number: "", name: "", preferred_language: "en" });
  const [loading, setLoading] = useState(false);
  const [msg, setMsg] = useState(null);

  const submit = async () => {
    setLoading(true);
    try {
      await axios.post(`${API}/api/patients/`, form);
      setMsg({ ok: true, text: "Patient registered ✓" });
      onCreated?.();
      setForm({ phone_number: "", name: "", preferred_language: "en" });
    } catch (e) {
      setMsg({ ok: false, text: e.response?.data?.detail || "Error" });
    } finally {
      setLoading(false);
    }
  };

  return (
    <div>
      <div style={style.form}>
        <div>
          <div style={{ fontSize: "11px", color: C.muted, marginBottom: "4px" }}>PHONE NUMBER</div>
          <input style={style.input} placeholder="+91 98765 43210" value={form.phone_number}
            onChange={e => setForm({ ...form, phone_number: e.target.value })} />
        </div>
        <div>
          <div style={{ fontSize: "11px", color: C.muted, marginBottom: "4px" }}>PATIENT NAME</div>
          <input style={style.input} placeholder="Full name" value={form.name}
            onChange={e => setForm({ ...form, name: e.target.value })} />
        </div>
        <div>
          <div style={{ fontSize: "11px", color: C.muted, marginBottom: "4px" }}>LANGUAGE</div>
          <select style={style.input} value={form.preferred_language}
            onChange={e => setForm({ ...form, preferred_language: e.target.value })}>
            <option value="en">English</option>
            <option value="hi">Hindi</option>
            <option value="ta">Tamil</option>
          </select>
        </div>
        <button style={style.btn(C.green)} onClick={submit} disabled={loading}>
          {loading ? "..." : "Register"}
        </button>
      </div>
      {msg && (
        <div style={{ fontSize: "12px", color: msg.ok ? C.green : C.red, marginTop: "-12px", marginBottom: "12px" }}>
          {msg.text}
        </div>
      )}
    </div>
  );
}

// ── Live sessions ticker ───────────────────────────────────────────────────

function LivePulse({ count }) {
  return (
    <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
      <div style={{
        width: "8px", height: "8px", borderRadius: "50%", background: C.green,
        boxShadow: `0 0 8px ${C.green}`,
        animation: "pulse 1.5s ease-in-out infinite",
      }} />
      <span style={{ fontSize: "13px", color: C.green }}>{count} active session{count !== 1 ? "s" : ""}</span>
    </div>
  );
}

// ── Main App ───────────────────────────────────────────────────────────────

export default function App() {
  const [stats, setStats] = useState(mockStats());
  const [latency, setLatency] = useState(mockLatency());
  const [trend, setTrend] = useState(mockTrend());
  const [appointments, setAppointments] = useState(mockAppointments());
  const [campaigns, setCampaigns] = useState(mockCampaigns());
  const [tab, setTab] = useState("overview");
  const [health, setHealth] = useState(null);

  // Poll health endpoint
  useEffect(() => {
    const poll = async () => {
      try {
        const r = await axios.get(`${API}/health`);
        setHealth(r.data);
      } catch {
        setHealth({ status: "unreachable" });
      }
    };
    poll();
    const id = setInterval(poll, 10000);
    return () => clearInterval(id);
  }, []);

  // Simulate live latency drift
  useEffect(() => {
    const id = setInterval(() => {
      const drift = () => Math.floor((Math.random() - 0.5) * 20);
      setLatency(l => ({
        stt: Math.max(80, l.stt + drift()),
        llm: Math.max(100, l.llm + drift()),
        tts: Math.max(30, l.tts + drift()),
        e2e: Math.max(250, l.e2e + drift()),
      }));
    }, 2000);
    return () => clearInterval(id);
  }, []);

  const tabs = ["overview", "appointments", "campaigns", "patients", "latency"];

  return (
    <div style={style.app}>
      <style>{`
        @import url('https://fonts.googleapis.com/css2?family=DM+Mono:wght@400;500&display=swap');
        * { box-sizing: border-box; }
        input:focus, select:focus { border-color: ${C.accent} !important; }
        @keyframes pulse { 0%,100%{opacity:1} 50%{opacity:0.4} }
        ::-webkit-scrollbar { width: 4px; } ::-webkit-scrollbar-track { background: ${C.bg}; }
        ::-webkit-scrollbar-thumb { background: ${C.border}; border-radius: 2px; }
      `}</style>

      {/* Header */}
      <div style={style.header}>
        <div style={{ display: "flex", alignItems: "center", gap: "20px" }}>
          <div style={style.logo}>⚕ AAROGYA VOICE AGENT</div>
          <div style={{ fontSize: "12px", color: C.muted }}>Clinical Appointment AI · v1.0.0</div>
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: "20px" }}>
          <LivePulse count={stats.active_sessions} />
          <div style={style.badge}>
            {health?.status === "ok" ? "● SYSTEM ONLINE" : "● CONNECTING..."}
          </div>
        </div>
      </div>

      {/* Nav tabs */}
      <div style={{ padding: "0 32px", background: C.surface, borderBottom: `1px solid ${C.border}`, display: "flex", gap: "0" }}>
        {tabs.map(t => (
          <button key={t} onClick={() => setTab(t)} style={{
            background: "none", border: "none", borderBottom: tab === t ? `2px solid ${C.accent}` : "2px solid transparent",
            color: tab === t ? C.accent : C.muted, padding: "12px 20px", cursor: "pointer",
            fontSize: "12px", letterSpacing: "0.08em", textTransform: "uppercase", fontFamily: "inherit",
          }}>
            {t}
          </button>
        ))}
      </div>

      {/* ─── OVERVIEW TAB ─── */}
      {tab === "overview" && (
        <>
          {/* Stat cards */}
          <div style={style.grid}>
            <StatCard label="Total Calls" value={stats.total_calls.toLocaleString()} />
            <StatCard label="Bookings Today" value={stats.bookings_today} color={C.green} />
            <StatCard label="Avg E2E Latency" value={stats.avg_e2e_ms} color={latency.e2e > 450 ? C.red : C.amber} suffix="ms" />
            <StatCard label="Active Sessions" value={stats.active_sessions} color={C.green} />
          </div>

          {/* Charts */}
          <div style={style.twoCol}>
            <div style={style.chartWrap}>
              <div style={style.sectionTitle}>Calls & Bookings (24h)</div>
              <ResponsiveContainer width="100%" height={200}>
                <BarChart data={trend} margin={{ top: 5, right: 10, left: -20, bottom: 5 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke={C.border} />
                  <XAxis dataKey="hour" tick={{ fill: C.muted, fontSize: 10 }} />
                  <YAxis tick={{ fill: C.muted, fontSize: 10 }} />
                  <Tooltip contentStyle={{ background: C.surface, border: `1px solid ${C.border}`, color: C.text, fontSize: "12px" }} />
                  <Bar dataKey="calls" fill={C.accentDim} radius={[3, 3, 0, 0]} />
                  <Bar dataKey="bookings" fill={C.green} radius={[3, 3, 0, 0]} />
                  <Legend wrapperStyle={{ fontSize: "11px", color: C.muted }} />
                </BarChart>
              </ResponsiveContainer>
            </div>

            <div style={style.chartWrap}>
              <div style={style.sectionTitle}>E2E Latency Trend (ms)</div>
              <ResponsiveContainer width="100%" height={200}>
                <LineChart data={trend} margin={{ top: 5, right: 10, left: -20, bottom: 5 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke={C.border} />
                  <XAxis dataKey="hour" tick={{ fill: C.muted, fontSize: 10 }} />
                  <YAxis tick={{ fill: C.muted, fontSize: 10 }} />
                  <Tooltip contentStyle={{ background: C.surface, border: `1px solid ${C.border}`, color: C.text, fontSize: "12px" }} />
                  <Line type="monotone" dataKey="e2e_ms" stroke={C.amber} strokeWidth={2} dot={false} />
                  <Line type="monotone" dataKey={() => 450} stroke={C.red} strokeWidth={1} strokeDasharray="4 4" dot={false} name="target" />
                </LineChart>
              </ResponsiveContainer>
            </div>
          </div>

          {/* Live latency breakdown */}
          <div style={{ padding: "0 32px 24px" }}>
            <div style={style.chartWrap}>
              <div style={style.sectionTitle}>Live Latency Breakdown — Last Turn</div>
              <div style={{ maxWidth: "500px" }}>
                <LatencyBar label="STT" value={latency.stt} max={200} color={C.accent} />
                <LatencyBar label="LLM" value={latency.llm} max={200} color={C.amber} />
                <LatencyBar label="TTS" value={latency.tts} max={100} color={C.green} />
                <div style={{ borderTop: `1px solid ${C.border}`, marginTop: "10px", paddingTop: "10px" }}>
                  <LatencyBar label="E2E" value={latency.e2e} max={450} color={latency.e2e > 450 ? C.red : C.green} />
                </div>
              </div>
              <div style={{ fontSize: "11px", color: C.muted, marginTop: "10px" }}>
                Target: 450ms · STT (Deepgram Nova-2) + LLM (Claude Sonnet) + TTS (ElevenLabs Turbo v2)
              </div>
            </div>
          </div>
        </>
      )}

      {/* ─── APPOINTMENTS TAB ─── */}
      {tab === "appointments" && (
        <div style={style.section}>
          <div style={style.sectionTitle}>Upcoming Appointments</div>
          <table style={style.table}>
            <thead>
              <tr>
                {["Patient", "Doctor", "Scheduled At", "Status", "Language"].map(h => (
                  <th key={h} style={style.th}>{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {appointments.map(a => (
                <tr key={a.id}>
                  <td style={style.td}>{a.patient}</td>
                  <td style={style.td}>{a.doctor}</td>
                  <td style={style.td}>{new Date(a.scheduled_at).toLocaleString("en-IN")}</td>
                  <td style={style.td}>
                    <span style={style.pill(statusColor(a.status))}>{a.status}</span>
                  </td>
                  <td style={style.td}>{langFlag[a.lang]} {a.lang.toUpperCase()}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* ─── CAMPAIGNS TAB ─── */}
      {tab === "campaigns" && (
        <div style={style.section}>
          <div style={style.sectionTitle}>Outbound Campaign Jobs</div>
          <table style={style.table}>
            <thead>
              <tr>
                {["Patient", "Type", "Status", "Scheduled At"].map(h => (
                  <th key={h} style={style.th}>{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {campaigns.map(c => (
                <tr key={c.id}>
                  <td style={style.td}>{c.patient}</td>
                  <td style={style.td}>
                    <span style={style.pill({ reminder: C.accent, follow_up: C.amber, rescheduling: C.green }[c.type] || C.muted)}>
                      {c.type}
                    </span>
                  </td>
                  <td style={style.td}>
                    <span style={style.pill({ pending: C.muted, in_progress: C.amber, completed: C.green, failed: C.red }[c.status] || C.muted)}>
                      {c.status}
                    </span>
                  </td>
                  <td style={style.td}>{new Date(c.scheduled_at).toLocaleString("en-IN")}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* ─── PATIENTS TAB ─── */}
      {tab === "patients" && (
        <div style={style.section}>
          <div style={style.sectionTitle}>Register New Patient</div>
          <PatientForm onCreated={() => {}} />
          <div style={{ ...style.sectionTitle, marginTop: "12px" }}>System Health</div>
          <div style={{ ...style.card, maxWidth: "400px" }}>
            {health ? (
              <>
                <div style={{ display: "flex", justifyContent: "space-between", marginBottom: "12px" }}>
                  <span style={{ color: C.muted, fontSize: "13px" }}>API Status</span>
                  <span style={{ color: health.status === "ok" ? C.green : C.red, fontSize: "13px" }}>{health.status}</span>
                </div>
                <div style={{ display: "flex", justifyContent: "space-between", marginBottom: "12px" }}>
                  <span style={{ color: C.muted, fontSize: "13px" }}>Redis</span>
                  <span style={{ color: health.redis ? C.green : C.red, fontSize: "13px" }}>{health.redis ? "connected" : "disconnected"}</span>
                </div>
                <div style={{ display: "flex", justifyContent: "space-between" }}>
                  <span style={{ color: C.muted, fontSize: "13px" }}>Server Time</span>
                  <span style={{ fontSize: "12px", color: C.muted }}>{health.timestamp?.slice(0, 19)}</span>
                </div>
              </>
            ) : <div style={{ color: C.muted, fontSize: "13px" }}>Checking...</div>}
          </div>
        </div>
      )}

      {/* ─── LATENCY TAB ─── */}
      {tab === "latency" && (
        <div style={style.section}>
          <div style={style.sectionTitle}>Latency Architecture</div>
          <div style={{ ...style.card, maxWidth: "600px", marginBottom: "24px" }}>
            <div style={{ fontSize: "13px", lineHeight: "1.8", color: C.text }}>
              <div style={{ marginBottom: "16px", color: C.accent, fontWeight: 700 }}>Pipeline: Voice In → Voice Out</div>
              {[
                ["1. Audio capture", "Twilio mulaw 8kHz stream → WebSocket"],
                ["2. STT", `Deepgram Nova-2 streaming (target: <200ms) — currently ${latency.stt}ms`],
                ["3. Language detect", "Deepgram detected_language + Unicode script heuristic"],
                ["4. Context load", "Redis O(1) hash fetch — session + patient memory"],
                ["5. LLM reasoning", `Claude Sonnet w/ tool-calling (target: <200ms) — currently ${latency.llm}ms`],
                ["6. Tool execution", "Async DB queries, results fed back into tool loop"],
                ["7. TTS synthesis", `ElevenLabs Turbo v2 streaming (target: <60ms) — currently ${latency.tts}ms`],
                ["8. Audio out", "Streamed chunks → Twilio media stream"],
              ].map(([step, desc]) => (
                <div key={step} style={{ display: "flex", gap: "12px", marginBottom: "8px" }}>
                  <span style={{ color: C.accent, minWidth: "180px" }}>{step}</span>
                  <span style={{ color: C.muted }}>{desc}</span>
                </div>
              ))}
              <div style={{ borderTop: `1px solid ${C.border}`, paddingTop: "12px", marginTop: "4px" }}>
                <span style={{ color: C.amber }}>E2E Total:</span>
                <span style={{ color: latency.e2e > 450 ? C.red : C.green, marginLeft: "12px", fontWeight: 700 }}>
                  {latency.e2e}ms {latency.e2e > 450 ? "⚠ OVER TARGET" : "✓ WITHIN TARGET"}
                </span>
              </div>
            </div>
          </div>

          <div style={style.sectionTitle}>Optimisations Applied</div>
          <div style={{ ...style.card, maxWidth: "600px" }}>
            {[
              ["Streaming TTS", "First audio chunk sent before full synthesis — cuts perceived latency"],
              ["Deepgram streaming", "Partial transcripts discarded; final transcript triggers LLM"],
              ["Redis memory", "O(1) session + patient context retrieval, no DB round-trip on every turn"],
              ["Tool loop cap", "Max 5 tool iterations to prevent runaway latency"],
              ["History window", "Only last 10 turns sent to LLM — keeps context window small"],
              ["Async throughout", "FastAPI + asyncpg + aioredis — no blocking I/O"],
              ["Barge-in", "Twilio clear event stops playback immediately on new speech"],
            ].map(([opt, desc]) => (
              <div key={opt} style={{ display: "flex", gap: "12px", marginBottom: "10px", alignItems: "flex-start" }}>
                <span style={{ color: C.green, fontSize: "11px", marginTop: "2px" }}>●</span>
                <div>
                  <div style={{ color: C.text, fontSize: "13px" }}>{opt}</div>
                  <div style={{ color: C.muted, fontSize: "12px" }}>{desc}</div>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
