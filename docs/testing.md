# 测试与验收策略

`make check` 是提交前统一入口，依次执行静态检查、严格类型检查、后端测试、前端测试和生产构建。

已自动化覆盖：

- 生效区间和课表状态机；
- 规则处理器版本化契约；
- 教师、学生、班级和同步走班约束；
- 求解器与独立校验器；
- 领域层架构边界；
- 登录、准备度、排课快照、求解、命令、撤销、发布、Excel 生成和下载闭环；
- Problem Details 前端错误契约；
- OpenAPI 类型生成与 TypeScript 构建。
- 每一项危险生产默认配置的启动失败；
- 教师本人课表隔离、无学生敏感字段和权限入口隐藏；
- 相同幂等键重复请求与不同请求体冲突；
- 软规则允许违反并扣分、连堂末节越界；
- 冻结迁移不导入实时 ORM 元数据，并在全新 SQLite 数据库上无漂移；
- Import Schema 单一事实来源与 AI JSON Schema；
- AES-GCM 密钥加密和 API 密钥遮罩；
- OpenAI 兼容模型发现、结构化响应和 Token 用量解析；
- 学生敏感信息检测后强制进入外发确认状态；
- AI 数据集确定性校验与多批次工作区原子提交；
- Excel/CSV 统一解析：BOM、GB18030 显式回退、重复表头、空文件、引号与跨行、
  参差行列、原始行号保留；
- 中文时段记法与 14 个学科的确定性归一化；
- 合成 `examples/school_data/` 名册 1761 学生 / 112 教师 / 39 行政班逐项核对与 SHA-256 固定；
- 导入分级校验（错误/警告/待补充）、映射修正后复检、重复导入不增重、幂等重放、
  未校验批次拒绝提交；
- 教师记录上的每日课时上限、连续课时上限、连堂禁止（硬）与偏好时段（软），
  在 CP-SAT 编译和独立校验器中分别实现并各自验证。

## 浏览器端到端测试

`apps/web/playwright.config.ts` 定义 Playwright 套件，用例位于 `apps/web/e2e/`。
每次运行自行创建临时数据库、存储目录与端口（后端 8123、前端 5199），
不会接触 `scheduler-dev.db`：

```bash
cd apps/web && npm run e2e          # 运行
cd apps/web && npm run e2e:report -- ../../output/playwright-report/chromium/"$RUN_ID"  # RUN_ID 为本次报告目录名
```

用例固定校验合成名册的 SHA-256。名单位于仓库内的 `examples/school_data/`，
也可用 `E2E_DATA_DIR` 指定。测试产物写入 `output/test-results/` 和
`output/playwright-report/`。

CI 运行 Chromium、Firefox 和 WebKit。单独执行 `make check` 时可用上述命令补做浏览器验证。

真实供应商调用不进入默认 CI。可以在隔离测试账号中执行 DeepSeek、Kimi、OpenRouter 冒烟测试，但必须使用脱敏资料、低额度密钥，并在测试后检查供应商用量。OCR 黄金样例应覆盖打印表格、旋转页面、模糊扫描和无文本层 PDF。

性能验收必须使用固定脱敏基准数据集并记录硬件、输入摘要、求解器版本、首次完整可行解时间和最终得分。软约束最优性不做绝对承诺，但不得以不完整方案冒充可发布方案。

CI 的数据库矩阵应包含全新 SQLite 迁移和 PostgreSQL/RLS 集成环境。PostgreSQL 用例必须
验证跨校读取与写入均被策略拒绝、Outbox `SKIP LOCKED` 只领取一次，以及同一学期并发发布
不会产生重叠生效区间。发布门禁顺序为 Ruff、MyPy、后端测试、前端测试、生产构建、全新
迁移检查和 `scripts/audit_data.py`。
