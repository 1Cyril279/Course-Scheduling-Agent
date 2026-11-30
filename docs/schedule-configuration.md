# 自定义作息与课程排课策略

本系统在自动排课前固定一份版本化作息。草稿可反复修改；发布时会校验并生成可排节次。新排课只读取最新已发布版本，历史课表继续读取创建时的作息快照。

## 作息版本

主要接口：

- `GET/POST /api/v1/terms/{term_id}/schedule-configs`
- `GET/PATCH /api/v1/schedule-configs/{config_id}`
- `POST /api/v1/schedule-configs/{config_id}/publish`
- `GET /api/v1/schedule-configs/{config_id}/periods`

状态依次为 `draft`、`published`、`archived`。更新和发布都必须提交 `expected_revision`。发布新版本会归档该学期此前的已发布版本，但不会改写旧课表、旧节次或排课快照。

`definition` 包含：

```json
{
  "profiles": [
    {
      "key": "weekday",
      "name": "周中作息",
      "blocks": [
        {
          "key": "m1",
          "name": "上午第1节",
          "kind": "lesson",
          "starts_at": "08:00",
          "duration_minutes": 40,
          "segment": "morning",
          "schedulable": true,
          "start_mode": "any",
          "can_chain_next": true
        }
      ]
    }
  ],
  "assignments": [
    {"day": 0, "profile_key": "weekday", "enabled": true}
  ],
  "time_bands": [
    {"key": "afternoon_first", "name": "下午第一节", "slots": ["0:7"]}
  ]
}
```

`kind` 支持 `lesson`、`study`、`break`、`activity`。`start_mode` 支持：

- `any`：允许单节开始，也允许连堂开始；
- `block_only`：只允许多节连堂从此开始；
- `continuation`：只能作为前一节连堂的后续；
- `disabled`：不能作为课程起点。

`can_chain_next=false` 会形成连堂边界，连堂不会跨越大课间、午休或学校指定的其他边界。

发布校验覆盖时间格式、时间重叠、重复模板/时间块、星期模板引用、连堂起点与后续边界、时间质量组中的失效节次，以及至少一个启用教学日。发布后同步更新 `Term.teaching_days`，供旧接口继续使用。

## 课程重要性

`GET/PUT /api/v1/course-priority-scheme` 维护学校级重要性方案。默认 A、B、C、D 从高到低，可改名、排序、调权重和增删档位。科目 `Subject.importance_tier` 是默认等级，课程任务 `CourseRequirement.importance_tier` 为空时继承科目，否则覆盖。

求解时，高等级课程只放大时段偏好等软目标。教师、教室、班级、学生冲突及“禁止”时段始终是硬约束。系统按本次排课的各档课程总量计算支配式权重，使一次高档课程的同级时段损失高于所有低档课程可获得的总收益。

## 时间质量组与四态策略

作息中的 `time_bands` 是老师命名的星期×实际节次集合，例如“下午第一节”“上午第一节”或“晚自习末节”。科目和课程任务的 `time_preferences` 使用时间组标识：

```json
{
  "afternoon_first": {"policy": "avoid", "priority": 5},
  "morning_first": {"policy": "forbidden", "priority": 5}
}
```

- `preferred`：软奖励，适合副科优先填充某些时段；
- `neutral`：不影响目标函数；
- `avoid`：软限制，`priority` 1–5，默认极高为 5；
- `forbidden`：硬限制，绝不进入课程可排集合。

课程任务按时间组逐项覆盖科目默认值。引用已从新作息删除的时间组会在保存或排课前检查中被拒绝。
