import React, { useEffect, useRef, useState } from "react";
import { api } from "../api";

export default function Verify() {
  const [data, setData] = useState(null);
  const [err, setErr] = useState("");
  const [overrideText, setOverrideText] = useState("");
  // 听法只在用户显式切换时变化，刷新投影不得翻听
  const sourceRef = useRef(null);
  const load = () =>
    api("/对读")
      .then((d) => {
        if (sourceRef.current && d.对拍?.听法 && sourceRef.current !== d.对拍.听法) {
          setErr(`听法帧间翻听：期望 ${sourceRef.current}，实得 ${d.对拍.听法}`);
        }
        sourceRef.current = d.对拍?.听法 ?? sourceRef.current;
        setData(d);
      })
      .catch((e) => setErr(String(e.message || e)));

  useEffect(() => { load(); }, []);

  const pickSource = async (source) => {
    try {
      setErr("");
      const r = await api("/对读/听法", { method: "POST", body: JSON.stringify({ source }) });
      sourceRef.current = r.设置?.source ?? source;
      load();
    } catch (e) { setErr(String(e.message || e)); }
  };

  const forceProjection = async () => {
    try {
      setErr("");
      await api("/对读/投影/强写", { method: "POST", body: JSON.stringify({ projection: overrideText }) });
      load();
    } catch (e) { setErr(String(e.message || e)); }
  };

  const clearProjection = async () => {
    try {
      setErr("");
      setOverrideText("");
      await api("/对读/投影/清除", { method: "POST" });
      load();
    } catch (e) { setErr(String(e.message || e)); }
  };

  const v = data?.对拍 || {};
  const receipt = data?.壬回执 || {};
  const isRed = v.对拍 === "红";
  const bookRow = (data?.投影 || []).find((r) => r.kind === "压力册");

  return (
    <div>
      <h1>对读</h1>
      <p className="lead">压力册投影与实测占用对拍。真源一次只听一种，对拍先红，再谈处决。</p>
      {err && <div className="err">{err}</div>}

      <div className="card">
        <h2>对读真源听法（二选一）</h2>
        <div className="row">
          <button
            className={v.听法 === "压力册" ? "primary" : "ghost"}
            onClick={() => pickSource("压力册")}
          >听压力册投影</button>
          <button
            className={v.听法 === "实测" ? "primary" : "ghost"}
            onClick={() => pickSource("实测")}
          >听实测占用</button>
          <button onClick={load}>刷新投影</button>
        </div>
        <div className="muted">当前听法：{v.听法 ?? "-"} · 对拍
          <span className={isRed ? "bad" : "ok"} style={{ marginLeft: 6, fontWeight: 700 }}>
            {v.对拍 ?? "-"}
          </span>
          {isRed && (v.红因 || []).length > 0 && (
            <span style={{ marginLeft: 8 }}>（{(v.红因 || []).join("；")}）</span>
          )}
        </div>
        <div className="muted" style={{ marginTop: 6 }}>
          采信判定：{v.采信判定 ?? "读不出"} · 对读可杀：
          <span className={v.对读可杀 === "是" ? "bad" : "ok"} style={{ marginLeft: 4 }}>
            {v.对读可杀 ?? "-"}
          </span>
          {data?.半压在途 && <span className="bad" style={{ marginLeft: 10 }}>· 半压在途未收口，改压感/处决已锁</span>}
        </div>
      </div>

      <div className="grid" style={{ marginTop: 12 }}>
        {/* 投影原文 与 占用拓印 必须并排，且不得抄成同一句 */}
        <div className="card">
          <h2>压力册投影原文</h2>
          <div style={{ fontSize: 13 }}>{v.投影原文 ?? "（缺对读投影区）"}</div>
          <div className="muted" style={{ marginTop: 8 }}>投影判定：
            <span className={v.投影判定 === "高压可杀" ? "bad" : "ok"}>{v.投影判定 ?? "读不出"}</span>
          </div>
          <div className="muted" style={{ marginTop: 4 }}>投影时刻：{bookRow?.at ?? "-"}</div>
        </div>
        <div className="card">
          <h2>实测占用拓印</h2>
          <div style={{ fontSize: 13 }}>
            占用 {v.占用?.used_mb ?? "-"}/{v.占用?.total_mb ?? "-"} MB
          </div>
          <div className="muted" style={{ marginTop: 8 }}>实测判定：
            <span className={v.实测判定 === "高压可杀" ? "bad" : "ok"}>{v.实测判定 ?? "读不出"}</span>
          </div>
          <div className="muted" style={{ marginTop: 4 }}>压力分 {v.压力分 ?? "-"} · 触发分 {v.触发分 ?? "（缺，对拍先红）"}</div>
        </div>
      </div>

      <div className="card" style={{ marginTop: 12 }}>
        <h2>壬回执（最近一条处决）</h2>
        {receipt && receipt.id != null ? (
          <table>
            <thead><tr><th>ID</th><th>进程</th><th>回执原文</th><th>壬字数</th><th>压感分</th><th>时刻</th></tr></thead>
            <tbody>
              <tr>
                <td>{receipt.id}</td>
                <td>{receipt.proc_name}</td>
                <td className={String(receipt.result).startsWith("成功") ? "ok" : "bad"}>{receipt.result}</td>
                <td>{receipt.字数}</td>
                <td>{receipt.score_seen}</td>
                <td>{receipt.at}</td>
              </tr>
            </tbody>
          </table>
        ) : (
          <div className="muted">尚无处决回执</div>
        )}
      </div>

      <div className="card" style={{ marginTop: 12 }}>
        <h2>强写压力册面（制造册面与实测不一致）</h2>
        <div className="muted" style={{ marginBottom: 8 }}>
          文案须含「高压可杀」或「已解除」判词，否则投影判定读不出、对拍先红。
        </div>
        <div className="row">
          <input
            style={{ flex: 1, minWidth: 260 }}
            value={overrideText}
            onChange={(e) => setOverrideText(e.target.value)}
            placeholder="例：占用低 仍 高压可杀（强写）"
          />
          <button className="primary" onClick={forceProjection}>强写投影</button>
          <button className="ghost" onClick={clearProjection}>清除强写</button>
        </div>
      </div>
    </div>
  );
}
