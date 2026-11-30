"use strict";
const $ = id => document.getElementById(id);
const view = document.body.dataset.view;
const names = {idle:"空闲",running:"运行中",stopping:"停止中",completed:"已完成",cancelled:"已停止",adjusting:"调节中",stable:"已稳定",hold:"PID 已冻结",off:"幅度已置零",fault:"异常"};
const phaseNames = {idle:"等待开始",cw:"DDS 常开",preparing:"下达准备参数",stabilizing:"等待 ART 稳定",sample_hold:"Sample and Hold",experiment:"脉冲与读出",recovering:"等待恢复",holding:"稳定保持",completed:"全部完成",cancelled:"已停止",fault:"异常停止"};
const colors = ["#138565", "#668bc4", "#d18b3f", "#9a71ae", "#c76470"];
let latest = null, busy = false, stopped = false, plan = [], job = null, draftMode = "rabi", tableKey = "", draftDirty = false;
const fmt = (v,n=3) => Number.isFinite(v) ? v.toFixed(n) : "—";
const text = (id,value) => { if ($(id)) $(id).textContent = value; };
function showError(message) { $("error").hidden = !message; text("error",message); }
async function post(path,data={}) {
  const r = await fetch(path,{method:"POST",headers:{"Content-Type":"application/json","X-Lab-Token":window.LAB_TOKEN},body:JSON.stringify(data)});
  const result = await r.json(); if (!r.ok) throw Error(result.error || "请求失败"); return result;
}
function action(id,callback) {
  if (!$(id)) return;
  $(id).addEventListener("click",async()=>{ $(id).disabled=true;showError("");try{await callback();}catch(e){showError(e.message);}finally{$(id).disabled=false;updateDisabled();} });
}
function number(id) {
  const value=Number($(id).value);
  if (!$(id).value.trim() || !Number.isFinite(value) || !$(id).checkValidity()) throw Error("请检查输入值和允许范围");
  return value;
}
function linspace(a,b,n) { if (!Number.isInteger(n)||n<1||n>201) throw Error("扫描点数必须是有效整数"); return Array.from({length:n},(_,i)=>n===1?a:a+(b-a)*i/(n-1)); }
function updateDisabled() {
  for (const id of ["generate","apply-json","start","apply","hold","off"]) if ($(id)) $(id).disabled=busy||stopped;
  if ($("start")) $("start").disabled=busy||stopped||draftDirty;
  if ($("cancel")) $("cancel").disabled=!busy||stopped;
  for (const id of ["shutdown","disturb"]) if ($(id)) $(id).disabled=stopped;
}
function setDraft(data,mode) {
  if(mode==="rabi") { if(!data?.groups?.length||!data?.pulse_us?.length) throw Error("Rabi 方案需要 groups 和 pulse_us"); job=data; }
  else { if(!Array.isArray(data)||!data.length) throw Error("功率扫描方案应为数组"); plan=data; }
  draftDirty=false; draftMode=mode; $("experiment-mode").value=mode;
  $("rabi-builder").hidden=mode!=="rabi"; $("power-builder").hidden=mode!=="power";
  $("plan-json").value=JSON.stringify(data,null,2); tableKey="";renderTable();
  text("plan-count",mode==="rabi"?`${job.groups.length} 组 × ${job.pulse_us.length} 点`:`${plan.length} 步`);
}
async function generate() {
  const common={ramp_s:number("ramp"),settle_s:number("settle"),tolerance_mw:number("band"),timeout_s:number("timeout")};
  if ($("experiment-mode").value==="rabi") {
    const entries=$("rabi-values").value.split(/[,，]/).map(x=>x.trim());
    if(entries.some(x=>!x)) throw Error("Rabi 频率列表中有空项");
    const rabis=entries.map(Number); if(rabis.some(x=>!Number.isFinite(x))) throw Error("Rabi 频率必须是数值");
    const result=await post("/api/rabi-plan",{rabi_mhz:rabis,pulse_start_us:number("pulse-start"),pulse_stop_us:number("pulse-stop"),pulse_points:number("pulse-count"),atoms_per_point:number("atoms"),point_interval_s:number("point-wait"),...common});
    setDraft(result,"rabi");
  } else {
    const mode=$("scan-mode").value;
    const fs=mode==="power"?[number("f-start")]:linspace(number("f-start"),number("f-end"),number("f-count"));
    const ps=mode==="frequency"?[number("p-start")]:linspace(number("p-start"),number("p-end"),number("p-count"));
    setDraft(ps.flatMap(p=>fs.map(f=>({frequency_hz:f*1e6,power_mw:p,dwell_s:number("dwell"),...common}))),"power");
  }
}
function tableRow(values,tag="td") { const tr=document.createElement("tr");for(const value of values){const cell=document.createElement(tag);cell.textContent=value;tr.append(cell);}return tr; }
function renderTable() {
  if(view!=="master")return;
  const s=latest?.sequence;
  const mode=busy?s.mode:draftMode;
  const currentJob=busy&&s.mode==="rabi"?s.rabi_job:job;
  const currentPlan=busy&&s.mode==="power"?s.plan:plan;
  let headers,rows;
  if(mode==="rabi"&&currentJob){
    headers=["Ω/2π MHz","420 nm mW","DDS MHz","准备确认","完成点"];
    const same=s?.mode==="rabi"&&JSON.stringify(s.rabi_job)===JSON.stringify(currentJob);
    rows=currentJob.groups.map((g,i)=>{const p=g.prepare;const n=same?s.results.filter(r=>r.group===i+1).length:0;const prep=same?s.prepared.filter(r=>r.group===i+1).length:0;return [fmt(g.nominal_rabi_mhz,2),fmt(p.power_mw),fmt(p.frequency_hz/1e6,3),`${prep} 次`,`${n} / ${currentJob.pulse_us.length}`];});
  }else{
    headers=["步骤","DDS MHz","目标 mW","保持 s","状态"];
    const same=s?.mode==="power"&&JSON.stringify(s.plan.map(r=>[r.frequency_hz,r.power_mw,r.dwell_s]))===JSON.stringify(currentPlan.map(r=>[r.frequency_hz,r.power_mw,r.dwell_s]));
    rows=currentPlan.map((r,i)=>[i+1,fmt(r.frequency_hz/1e6,2),fmt(r.power_mw,2),fmt(r.dwell_s,1),same&&i<s.results.length?"完成":same&&i===s.index&&busy?"进行中":"待执行"]);
  }
  const key=JSON.stringify([headers,rows]);if(key===tableKey)return;tableKey=key;
  $("table-head").replaceChildren(tableRow(headers,"th"));$("steps").replaceChildren(...rows.map(r=>tableRow(r)));
}
function plot(id,series,xmin,xmax,ymin,ymax,unit="s") {
  const canvas=$(id);if(!canvas)return;const ratio=window.devicePixelRatio||1,w=canvas.clientWidth,h=canvas.clientHeight;if(!w)return;
  canvas.width=w*ratio;canvas.height=h*ratio;const ctx=canvas.getContext("2d");ctx.scale(ratio,ratio);
  const m={l:48,r:18,t:18,b:30},pw=w-m.l-m.r,ph=h-m.t-m.b;
  const x=v=>m.l+(v-xmin)/Math.max(1e-9,xmax-xmin)*pw,y=v=>m.t+(ymax-v)/(ymax-ymin)*ph;
  ctx.font='10px "Segoe UI",sans-serif';ctx.textAlign="right";
  for(let i=0;i<=4;i++){const v=ymin+(ymax-ymin)*i/4;ctx.strokeStyle="#edf2ef";ctx.beginPath();ctx.moveTo(m.l,y(v));ctx.lineTo(w-m.r,y(v));ctx.stroke();ctx.fillStyle="#8a9b90";ctx.fillText(v.toFixed(ymax<=1.1?2:1),m.l-8,y(v)+3);}
  ctx.textAlign="center";for(let i=0;i<=4;i++){const v=xmin+(xmax-xmin)*i/4;ctx.fillText(v.toFixed(unit==="μs"?2:0)+unit,x(v),h-8);}
  ctx.save();ctx.beginPath();ctx.rect(m.l,m.t,pw,ph);ctx.clip();
  for(const s of series){ctx.strokeStyle=s.color;ctx.fillStyle=s.color;ctx.lineWidth=1.6;ctx.setLineDash(s.dash||[]);ctx.beginPath();let first=true;for(const [t,v]of s.points){if(!Number.isFinite(v)||t<xmin){first=true;continue;}if(first){ctx.moveTo(x(t),y(v));first=false;}else ctx.lineTo(x(t),y(v));}if(!s.dots)ctx.stroke();if(s.dots){for(const[t,v]of s.points){ctx.beginPath();ctx.arc(x(t),y(v),3,0,Math.PI*2);ctx.fill();}}}ctx.restore();
}
function livePlot(id,samples,columns,ymin,ymax) {
  const end=samples.length?samples.at(-1)[0]:60,start=Math.max(0,end-60);
  plot(id,columns.map(s=>({...s,points:samples.map(r=>[r[0],r[s.column]])})),start,Math.max(start+10,end),ymin,ymax);
}
function renderMaster(data) {
  const s=data.sequence, rabi=s.mode==="rabi"&&s.rabi_job;
  text("seq-state",names[s.state]);$("seq-state").className="badge "+s.state;
  text("progress",`${s.results.length} / ${rabi?s.rabi_job.groups.length*s.rabi_job.pulse_us.length:s.plan.length}`);
  text("current-condition",rabi&&s.index>=0?`Ω/2π ${fmt(s.rabi_job.groups[s.index].nominal_rabi_mhz,2)} MHz`:s.index>=0?`第 ${s.index+1} 步`:"—");
  text("phase-name",phaseNames[s.phase]||s.phase);text("seq-summary",s.error||(busy&&rabi?`第 ${s.index+1} 组 · 第 ${s.point_index+1} 个脉冲时长点`:(s.state==="completed"?"本轮实验完成，原始计数与准备确认已保留":"每个点必须获得 ART 稳定确认才能执行")));
  for(const node of document.querySelectorAll("[data-phase]"))node.classList.toggle("current",node.dataset.phase===s.phase&&busy);
  renderTable();
  const shown=rabi?s.rabi_job:job;$("rabi-panel").hidden=!shown||(busy&&s.mode!=="rabi");
  if(shown){const series=[];$("rabi-legend").replaceChildren(...shown.groups.map((g,i)=>{const span=document.createElement("span");span.style.color=colors[i%colors.length];span.textContent=`● 名义 ${fmt(g.nominal_rabi_mhz,2)} MHz`;return span;}));
    for(let i=0;i<shown.groups.length;i++){const rows=rabi?s.results.filter(r=>r.group===i+1).sort((a,b)=>a.pulse_us-b.pulse_us):[];series.push({color:colors[i%colors.length],dash:[4,4],points:rows.map(r=>[r.pulse_us,r.model_survival])},{color:colors[i%colors.length],dots:true,points:rows.map(r=>[r.pulse_us,r.survival])});}
    plot("rabi-chart",series,shown.pulse_us[0],shown.pulse_us.at(-1),0,1,"μs");}
  $("events").replaceChildren(...s.events.slice(-10).reverse().map(e=>{const div=document.createElement("div");div.className="event";const t=document.createElement("time"),label=document.createElement("span");t.textContent=e.time;label.textContent=e.text;div.append(t,label);return div;}));
}
function renderArt(data) {
  const a=data.art;text("power",fmt(a.measured_mw));text("target",fmt(a.target_mw));text("tolerance","±"+fmt(a.tolerance_mw)+" mW");text("reason",a.reason||"等待测量");text("art-state",a.state!=="fault"&&a.scan_policy==="freeze"?"Sample & Hold":names[a.state]||"连接中");
  text("scan-policy",a.scan_policy==="freeze"?"幅度锁定 · 暗信号不进入 PID":"闭环只在常开准备阶段调节");text("owner",busy?"总时序正在使用 ART":"手动控制可用");
  const max=Math.ceil(Math.max(1,...data.samples.map(r=>Math.max(r[1]||0,r[3]||0)))*1.15*2)/2;
  livePlot("power-chart",data.samples,[{column:1,color:"#d69430",dash:[6,5]},{column:2,color:"#688dc5",dash:[2,4]},{column:3,color:"#138565"}],-.05,max);
}
function renderDds(data) {
  const d=data.art.dds||{};text("frequency",fmt(d.frequency_hz/1e6));text("amplitude",fmt(d.amplitude,4));text("pulse-count",d.pulse_count??0);text("last-pulse",fmt(d.last_pulse_us,3));text("gate-state",d.gate_open?"门控常开 · CW":"门控关闭 · 幅度保持");text("saturation",d.saturated?"已到上限":"未到上限");
  livePlot("frequency-chart",data.samples,[{column:4,color:"#688dc5"}],60,100);livePlot("amplitude-chart",data.samples,[{column:5,color:"#9a71ae"}],0,.45);
}
function render(data) {
  latest=data;busy=["running","stopping"].includes(data.sequence.state);updateDisabled();
  if(view==="master")renderMaster(data);if(view==="art")renderArt(data);if(view==="dds")renderDds(data);
  text("connection","● 本地服务已连接");
}
async function poll(){if(stopped)return;try{const r=await fetch("/api/state");if(!r.ok)throw Error("服务响应异常");const data=await r.json();if(!stopped)render(data);}catch(e){text("connection","本地服务连接中断");showError(e.message);}if(!stopped)setTimeout(poll,200);}
if(view==="master"){
  action("generate",generate);action("apply-json",()=>{const data=JSON.parse($("plan-json").value);setDraft(data,Array.isArray(data)?"power":"rabi");});
  action("start",()=>draftMode==="rabi"?post("/api/start-rabi",{job}):post("/api/start",{plan}));action("cancel",()=>post("/api/cancel"));
  action("shutdown",async()=>{await post("/api/shutdown");stopped=true;updateDisabled();text("connection","仿真已结束，可重新双击启动脚本");});
  $("experiment-mode").addEventListener("change",()=>{draftDirty=true;const mode=$("experiment-mode").value;$("rabi-builder").hidden=mode!=="rabi";$("power-builder").hidden=mode!=="power";$("start").disabled=true;text("plan-count","请重新生成方案");});
  fetch("/api/rabi-demo").then(r=>r.json()).then(data=>{setDraft(data,"rabi");poll();}).catch(e=>showError(e.message));
}else{
  action("apply",()=>post("/api/command",{action:"set",frequency_hz:number("manual-f")*1e6,power_mw:number("manual-p"),ramp_s:.4}));
  action("hold",()=>post("/api/command",{action:"hold"}));action("off",()=>post("/api/command",{action:"off"}));
  action("disturb",()=>post("/api/disturb",{transmission:Number($("transmission").value)}));poll();
}
window.addEventListener("resize",()=>{if(latest)render(latest);});
