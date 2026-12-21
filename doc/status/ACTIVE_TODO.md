---
kind: reference
status: active
scope: project.backlog
authority: canonical
owner: ART Oscilloscope maintainers
last_verified: "2026-12-21"
applies_to: ART Oscilloscope active backlog
source: project-maintained
source_commit: 9f6e579467f81732e04765e9875fb8b0fc61c1e3
---

# 活跃待办

本页只维护未完成事项和验收方式，不累计历史已完成项。已实现状态见 [NOW](../current/NOW.md)，历史清单见 [归档](../archive/INDEX.md)。

## P2：端到端与交互验收

- [ ] 实测硬件一次重连：在获准条件下验证启动失败、USB 断连、读取/rearm 故障与资源无法释放；按故障编号保存首次错误、一次重连、成功或人工处理终态的硬件日志，确认不切模拟、不自动重启，恢复采集后真实输出保持暂停。验证日志目录不可写时的错误提示和现场存储路径。

- [ ] 平坦脉冲平台实测：记录正常噪声、共同时间漂移、边沿跨窗和单点尖峰时的 Mean/Vpp、容差、误报率与实际反馈影响；据此确定容差，并决定是否将超限升级为反馈暂停。首版仅日志与弹窗，不自动暂停。

- [ ] 按 [ART 采集验收](../guides/ART_ACCEPTANCE.md) 在指定测试台完成实机采集和报告复核。记录实物身份、驱动版本、运行编号、配置命令、各段首帧、参考信号偏差及独立的 Task 释放确认。
- [ ] 在获准工况下记录连续与有限模式正常等待、配置失败恢复和静默断流。核对读取超时、帧长、断流时限、实际状态时间、恢复首帧与输出端记录，确认仅在手动放行后使用新的有效帧写入。
- [ ] RPyC 设定值服务跨主机连通性及实际反馈验收：核对双向 TLS、令牌、worker 范围、监听地址和防火墙，在批准范围内验证目标切换与误差保护；本机 loopback 和隔离 UI 测试不代替此项。
- [ ] RTMQ 服务契约和 set_sideband 参数/单位兼容性确认；完成端到端发送记录。
- [ ] DAC read/b_voltage/set_ab(0,b) 服务兼容性、反馈极性与 B 通道限幅实机验收，记录 A 通道归零行为。
- [ ] 多 worker 负载验收：已有 10 个 worker 的离线隔离回归，需评估实际链路下的端到端延迟及更大负载；旧清单的 <20 ms 是目标，不是当前保证。
- [ ] 保存配置和修改测量规格不卡顿的交互记录；同类错误弹窗去重/限流。
- [ ] 后续 ART/反馈长跑记录固定代码、配置、设备、时长和原始日志；历史长跑陈述未在本轮刷新。

## P3：明确需求后再实现的扩展

- [ ] 连接池 min_size / idle_timeout 生效或明确移除无效配置。
- [ ] Vrms/Freq/Period/DutyCycle 等测量扩展；当前有四种标量特征及 Ratio 派生比值。
- [ ] 反馈卡片内 MiniChart 趋势图、数据到达状态灯高亮、拖拽排序。
- [ ] ring_buffer、批量发送、多级 PID、Web/REST 监控、串口/Modbus 反馈、HDF5 波形记录与回放、更多触发类型、exe 打包发布：保留规划，不视为当前功能。

功能推进时按 [AGENTS](../../AGENTS.md) 的职责边界实现，更新对应规范；项目状态只更新 NOW，待办只在本页关闭。
