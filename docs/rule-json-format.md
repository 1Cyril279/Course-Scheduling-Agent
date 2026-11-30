# 规则 JSON 标准格式

本文档面向 API 集成、数据迁移和开发人员。教务人员应通过规则中心的中文模板和选择器配置规则，无需手工编写 JSON。

## 1. 标准请求结构

创建规则使用 `POST /api/v1/rules`：

```json
{
  "term_id": "term-id",
  "rule_type": "daily_maximum",
  "schema_version": 1,
  "scope": {
    "type": "requirement",
    "requirement_ids": ["requirement-id"]
  },
  "hardness": "hard",
  "weight_level": 5,
  "parameters": {
    "maximum": 1
  },
  "effective_from": "2026-09-01",
  "effective_to": "2027-01-31",
  "enabled": true
}
```

字段约定：

| 字段 | 必填 | 说明 |
|---|---|---|
| `term_id` | 是 | 当前学校中规则所属的学期 ID。 |
| `rule_type` | 是 | 规则类型，见下方 12 种标准类型。 |
| `schema_version` | 否 | 规则结构版本。除连堂规则当前为 `2` 外，其余类型当前为 `1`。 |
| `scope` | 是 | 规则作用范围。引用对象必须属于当前学校、学期和用户权限范围。 |
| `hardness` | 否 | `hard` 表示必须满足，`soft` 表示进入优化目标。 |
| `weight_level` | 否 | 1–5，分别表示较低、一般、较高、很高、极高；硬规则通常使用 5。 |
| `parameters` | 是 | 由 `rule_type` 决定的规则参数。无参数规则使用空对象 `{}`。 |
| `effective_from` | 否 | 生效日期，不得早于学期开始日期。 |
| `effective_to` | 否 | 结束日期，不得晚于学期结束日期，且不得早于开始日期。 |
| `enabled` | 否 | 是否启用，缺省为 `true`。 |

修改规则使用 `PATCH /api/v1/rules/{rule_id}`，采用并发版本保护：

```json
{
  "expected_revision": 3,
  "changes": {
    "weight_level": 4,
    "enabled": false
  }
}
```

`rule_type` 和 `schema_version` 不允许通过修改接口改变；需要更换类型时应新建规则。

## 2. 作用范围

```json
{"type": "all"}
```

```json
{"type": "grade", "grade": "高一"}
```

```json
{"type": "teacher", "teacher_ids": ["teacher-id-1", "teacher-id-2"]}
```

```json
{"type": "class", "target_ids": ["admin-class-id", "teaching-class-id"]}
```

```json
{"type": "requirement", "requirement_ids": ["requirement-id-1"]}
```

`target_ids` 可以引用行政班或教学班；`requirement_ids` 引用课程课时需求。服务端会拒绝不存在、跨学校、跨学期或超出年级授权范围的 ID。

## 3. 节次键

节次键统一使用 `"星期索引:节次序号"`：

```text
0:1  周一第 1 节
2:5  周三第 5 节
4:8  周五第 8 节
```

星期索引为周一 `0` 至周日 `6`。不同星期可以引用不同每日模板，因而同一节次序号在不同星期可以有不同名称和时间。接口同时兼容 `"星期索引:period_id"`，但导入、文档和新客户端应优先使用作息版本快照内的节次序号。节次必须存在于当前已发布作息中。

## 4. 12 种规则示例

下列对象均为完整请求中需要替换的 `rule_type`、`scope`、`hardness`、`weight_level` 和 `parameters`。其他顶层字段沿用第 1 节。

### 4.1 资源不可排

```json
{
  "rule_type": "resource_unavailable",
  "scope": {"type": "teacher", "teacher_ids": ["teacher-id"]},
  "hardness": "hard",
  "weight_level": 5,
  "parameters": {"slots": ["0:1", "0:2", "2:6"]}
}
```

### 4.2 固定时间

`occurrence` 从 `0` 开始，`0` 表示该课程任务本周第一次课。

```json
{
  "rule_type": "fixed_time",
  "scope": {"type": "requirement", "requirement_ids": ["requirement-id"]},
  "hardness": "hard",
  "weight_level": 5,
  "parameters": {"slot": "0:1", "occurrence": 0}
}
```

### 4.3 同时上课

```json
{
  "rule_type": "simultaneous",
  "scope": {"type": "all"},
  "hardness": "hard",
  "weight_level": 5,
  "parameters": {"requirement_ids": ["requirement-id-1", "requirement-id-2"]}
}
```

### 4.4 不得同时上课

```json
{
  "rule_type": "not_simultaneous",
  "scope": {"type": "all"},
  "hardness": "hard",
  "weight_level": 5,
  "parameters": {"requirement_ids": ["requirement-id-1", "requirement-id-2"]}
}
```

### 4.5 连堂规则

```json
{
  "rule_type": "consecutive",
  "schema_version": 2,
  "scope": {"type": "requirement", "requirement_ids": ["requirement-id"]},
  "hardness": "hard",
  "weight_level": 5,
  "parameters": {
    "block_length": 2,
    "block_occurrences_per_week": 2,
    "single_occurrences_per_week": 1
  }
}
```

上例表示每周两次双节连堂和一次单节，共 `2 × 2 + 1 = 5` 个基础课时。合计必须与所选课程任务的 `weekly_lessons` 完全一致。`block_length` 允许 2–6。

历史 `schema_version: 1` 的 `{"duration": 2}` 仍可读取，并解释为“一次双节连堂＋剩余周课时为单节”；新客户端不得再创建该格式。

### 4.6 每日最多次数

```json
{
  "rule_type": "daily_maximum",
  "scope": {"type": "requirement", "requirement_ids": ["requirement-id"]},
  "hardness": "hard",
  "weight_level": 5,
  "parameters": {"maximum": 1}
}
```

### 4.7 最少分布天数

```json
{
  "rule_type": "minimum_distribution",
  "scope": {"type": "requirement", "requirement_ids": ["requirement-id"]},
  "hardness": "soft",
  "weight_level": 3,
  "parameters": {"days": 3}
}
```

### 4.8 课程先后顺序

```json
{
  "rule_type": "precedence",
  "scope": {"type": "all"},
  "hardness": "hard",
  "weight_level": 5,
  "parameters": {
    "before_requirement_id": "requirement-id-1",
    "after_requirement_id": "requirement-id-2"
  }
}
```

### 4.9 教师连续授课上限

```json
{
  "rule_type": "teacher_continuity",
  "scope": {"type": "teacher", "teacher_ids": ["teacher-id"]},
  "hardness": "hard",
  "weight_level": 5,
  "parameters": {"maximum": 3}
}
```

### 4.10 教师课表紧凑

```json
{
  "rule_type": "teacher_compactness",
  "scope": {"type": "teacher", "teacher_ids": ["teacher-id"]},
  "hardness": "soft",
  "weight_level": 4,
  "parameters": {}
}
```

### 4.11 主科尽量上午

```json
{
  "rule_type": "morning_preference",
  "scope": {"type": "grade", "grade": "高一"},
  "hardness": "soft",
  "weight_level": 4,
  "parameters": {}
}
```

### 4.12 尽量少改原课表

```json
{
  "rule_type": "preserve_base_schedule",
  "scope": {"type": "all"},
  "hardness": "soft",
  "weight_level": 5,
  "parameters": {}
}
```

## 5. 校验与错误响应

规则保存前会校验：

- 类型和 `schema_version` 是否已注册；
- 必填参数、正整数和字符串数组格式；
- 节次是否属于当前学期；
- 教师、班级和课程任务引用是否有效；
- 年级权限和日期范围；
- 连堂次数、长度和单节次数之和是否等于课程周课时；
- 修改请求的 `expected_revision` 是否仍为最新。

错误使用 `application/problem+json`：

```json
{
  "title": "规则配置无效",
  "status": 409,
  "detail": "规则引用了当前学期不存在的节次",
  "code": "rule.invalid_slot",
  "field_errors": {
    "parameters": ["slots 包含不存在的节次"]
  },
  "trace_id": "trace-id"
}
```

客户端应根据 `code` 和 `field_errors` 标记对应中文表单字段，不应只显示原始 JSON 或内部异常。

## 6. 版本兼容

- `rule_type + schema_version` 唯一确定处理器语义。
- 已保存的历史版本必须继续可读、可求解、可复检。
- 改变字段含义时必须新增 `schema_version`，不得静默修改旧版本。
- `GET /api/v1/rule-catalog` 是当前服务器支持能力的权威目录；客户端不应提交目录中不存在的组合。
- 连堂规则 v1 是只读兼容格式；目录只返回供新建使用的 v2。
