# 软件架构总览

## 架构目标

系统采用“领域模块化单体 + 独立任务 Worker”。PostgreSQL 是唯一业务事实来源；Redis 只用于任务投递和短期通知；文件存入 S3 兼容存储。该边界既避免首版微服务的运维复杂度，也允许将求解、导入和导出按资源需求独立扩容。

```mermaid
flowchart LR
    U["教务用户"] --> W["React Web"]
    W --> A["FastAPI"]
    A --> P[("PostgreSQL")]
    A --> O["事务 Outbox"]
    O --> D["Outbox Publisher"]
    D --> R[("Redis / Celery")]
    R --> G["通用 Worker"]
    R --> S["求解 Worker"]
    R --> I["AI / OCR Worker"]
    G --> F[("S3 / MinIO")]
    S --> V["SolverPort / CP-SAT"]
    I --> L["LanguageModelPort"]
    I --> X["DocumentExtractorPort / OcrPort"]
    G --> P
    S --> P
    A -. "SSE" .-> W
```

## 代码边界

- `apps/web`：页面、交互状态和 OpenAPI 生成客户端。
- `apps/api`：HTTP 进程入口；只负责装配。
- `apps/worker`：任务路由、Outbox 发布和 Worker 入口。
- `backend/modules/*/domain.py`：实体、值对象、不变量和规则契约，不允许引用框架。
- `backend/services`：应用用例和事务编排。
- `backend/infrastructure`：SQLAlchemy、文件存储及外部设施。
- `backend/solver`：求解端口、CP-SAT 适配器和独立结果校验器。
- `contracts`：后端导出的 OpenAPI 与前端生成类型。

架构测试会阻止领域层依赖 FastAPI、SQLAlchemy、Celery 或 OR-Tools。

## 关键业务不变量

1. 所有学校业务记录都携带 `school_id`；PostgreSQL RLS 作为应用授权之外的第二道隔离。
2. 已发布课表不可原地修改；修改必须产生派生版本。
3. `incomplete_draft` 永远不能发布。
4. 发布前重新验证课时完整性、资源占用、学生冲突、同步走班和生效区间。
5. 同步走班组以“组 + 第几次课”为移动和求解原子。
6. 排课任务引用不可变输入快照、规则版本和 SHA-256 摘要。
7. 人工编辑使用带幂等键和期望版本号的命令，不保存整份课表副本。
8. 求解器输出必须通过独立校验器；校验器不复用 CP-SAT 的约束实现。
9. AI 只生成导入草稿；所有模型输出必须经统一 Import Schema 和确定性校验。
10. AI 混合导入工作区按依赖顺序单事务提交，禁止部分成功。

## 一致性与可靠性

业务变更和 Outbox 消息在同一数据库事务提交。发布器按学校设置 RLS 上下文并以 `FOR UPDATE SKIP LOCKED` 领取消息；任务按业务状态实现至少一次投递下的幂等。API 重启不影响 Worker。Redis 丢失后，未发布的 Outbox 记录仍可重新投递。

## 前端状态策略

TanStack Query 保存服务端事实；工作台 reducer 保存当前编辑会话和命令历史。拖放只提交服务端预判结果，前端不实现第二套冲突算法。所有可写请求由 HttpOnly Session、CSRF Token、权限动作和乐观锁共同保护。
