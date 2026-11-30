export type NavigationItem = {
  to: string;
  label: string;
  permissions?: string[];
};

/** Single source for the dock links and the global-search destinations. */
export const navigation: NavigationItem[] = [
  { to: "/", label: "总览", permissions: ["data.view"] },
  {
    to: "/accounts",
    label: "账号管理",
    permissions: ["account.manage", "role.manage", "account.audit.view"],
  },
  { to: "/data", label: "排课数据", permissions: ["data.view"] },
  { to: "/imports", label: "数据导入", permissions: ["data.manage"] },
  { to: "/ai-schedule", label: "AI 对话排课", permissions: ["ai.convert"] },
  {
    to: "/ai-settings",
    label: "AI 接入配置",
    permissions: ["ai.provider.personal.manage"],
  },
  { to: "/walking", label: "选科走班", permissions: ["data.manage"] },
  { to: "/rules", label: "约束设置", permissions: ["rules.manage"] },
  { to: "/schedule", label: "自动排课", permissions: ["schedule.run"] },
  {
    to: "/workbench",
    label: "课表工作台",
    permissions: [
      "schedule.view.all",
      "schedule.view.own",
      "schedule.view.published",
    ],
  },
  {
    to: "/versions",
    label: "版本发布",
    permissions: ["schedule.publish", "report.export"],
  },
];

export function canAccess(
  permissions: string[] | undefined,
  granted: string[] | undefined,
): boolean {
  if (!permissions) return true;
  if (!granted) return false;
  return permissions.some(
    (permission) => granted.includes("*") || granted.includes(permission),
  );
}

export function visibleNavigation(
  granted: string[] | undefined,
): NavigationItem[] {
  return navigation.filter((item) => canAccess(item.permissions, granted));
}
