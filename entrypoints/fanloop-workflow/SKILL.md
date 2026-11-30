---
name: fanloop-workflow
description: 继续已初始化的 Fanloop Requirement、检查 pinned Runtime 状态，或为已授权的当前 Step 查找可选 Skill。新品流程使用 Codex 插件；不创建新生产 Workflow。
---

# Fanloop 旧 Requirement 兼容入口

Fanloop 继续保留通用 Runtime，但当前生产产品工作流已迁移为 `second-brain-agent/plugins/` 下的 Codex 插件。本 Release 的 `routes.yaml` 没有新场景。

## 选择入口

- 用户要制卡、记日记、做账户早报或 TradingView 回测：读取 `second-brain-agent/plugins/` 下对应插件，不创建 Requirement。
- 用户要修改代码、设计或编辑文档：直接按任务执行，不把普通任务改造成 Workflow。
- 用户明确要继续一个已经存在的 Fanloop Requirement：使用该 Root 的固定控制器读取最新 Status，按 pinned 快照继续；不切换到新配置，也不升级成插件运行。

## 旧 Requirement

解析绝对 Requirement Root 后，先检查 `<ROOT>/bound-release-home/current/bin/fanloop`。存在时设置对应的 `FANLOOP_DATA_HOME` 和四个 Skill Root，清除 `FANLOOP_CONFIG_SOURCE`，只用该控制器执行 `flow status`。失败就报告阻塞，不回退到全局 current、其他 Release 或改写 State。

没有固定控制器的历史 Root 只读检查；不得伪造控制器或为旧 State 提供迁移。

## 当前 Step 与可选 Skill

- 以刚读取的 Status 为本轮任务边界。当前 Step、适用公共指导和所选 Condition/Route 分支中 `optional=false` 的 Skill 仍是必需项；互斥分支按实际结果选择。
- 需要辅助方法时，用上节确定的同一固定控制器、同一绝对 Root 执行 `flow skills --root <ROOT>`。以返回的 `data.skill_root` 和条目 `id`、`description`、`path` 定位本 Workflow 的完整技能库，不猜全局目录。目录查询不受支持或失败时，按上节报告限制，不切换控制器或 Root。
- 目录包括未绑定当前 Step 的 Skill。按当前目标选择额外方法，只完整读取所选 `SKILL.md` 及其要求的引用，不通读全库；额外方法仅辅助本步，不替代必需项或改变当前 Step、Conditions、Routes。
- 方法中的后续操作须服从当前任务范围和授权。要求冲突或缺必需工具时，按既有流程报告阻塞；Skill 文案不授予额外写入或跳转权限。
- 当前执行者是 `human` 或状态为 `awaiting_confirmation` 时，只展示待审/待确认信息并等待真人回应，可选 Skill 不启动后续业务执行。
- 目录查询和方法选择只是导航，不是执行回执或业务完成证据。获授权继续本步时，用同一控制器和 Root 按当前 Status 与真实证据提交既有 progress/result，再读取 Status；只读检查不提交报告。

## 新 Root 边界

`routes.yaml` 的 `scenarios` 为空。不要猜 Workflow ID、调用 `flow init`、恢复已退役包或把 Codex 插件包装成 Workflow。需要新产品流程时，在父仓库新建或维护插件 Skill。

已有 Requirement 的 Status、Prompt、Condition、Route 和 pinned Skill 是它的历史事实；只有用户明确要求继续该旧 Run 时才恢复。
