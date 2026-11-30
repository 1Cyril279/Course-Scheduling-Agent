// @vitest-environment jsdom
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, expect, it, vi } from "vitest";
import { api, type BatchCredentials, type BatchPreview } from "../api/client";
import AccountBatchDialog from "./AccountBatchDialog";
vi.mock("./AccountDialog", () => ({
  default: ({ children }: { children: ReactNode }) => <div>{children}</div>,
}));
let root: Root | null = null;
let container: HTMLDivElement;
const role = {
  id: "teacher-role",
  name: "教师",
  base_role: "teacher" as const,
  built_in: true,
  permissions: ["schedule.view.own"],
  revision: 1,
  user_count: 1,
  editable: false,
  assignable: true,
  created_by: null,
};
const checked: BatchPreview = {
  valid: true,
  rows: [
    {
      row_number: 1,
      data: {
        username: "teacher_T1",
        display_name: "测试老师",
        role_id: "teacher-role",
        role_revision: 1,
        teacher_id: "t1",
        grade_scope: [],
        active: true,
      },
      permissions: ["schedule.view.own"],
      errors: {},
    },
  ],
};
async function setup() {
  vi.spyOn(api, "accountRoles").mockResolvedValue([role]);
  vi.spyOn(api, "permissionCatalog").mockResolvedValue({
    permissions: [
      {
        code: "schedule.view.own",
        name: "查看本人课表",
        group: "排课",
        dependencies: [],
      },
    ],
    templates: [],
  });
  vi.spyOn(api, "accountOptions").mockResolvedValue({
    grades: ["高一"],
    teachers: [
      {
        id: "t1",
        name: "测试老师",
        employee_no: "T1",
        existing_account_username: null,
      },
      {
        id: "t2",
        name: "已有老师",
        employee_no: "T2",
        existing_account_username: "existing",
      },
    ],
  });
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  await act(async () =>
    root?.render(
      <QueryClientProvider client={client}>
        <AccountBatchDialog onClose={() => {}} onCreated={async () => {}} />
      </QueryClientProvider>,
    ),
  );
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}
function button(name: string) {
  return Array.from(container.querySelectorAll("button")).find(
    (item) => item.textContent === name,
  )!;
}
afterEach(async () => {
  await act(async () => root?.unmount());
  container?.remove();
  root = null;
  vi.restoreAllMocks();
});
it("skips existing teacher accounts and only enables creation after a valid precheck", async () => {
  vi.spyOn(api, "batchPreview").mockResolvedValue({
    ...checked,
    valid: false,
    rows: [{ ...checked.rows[0], errors: { username: "账号重复" } }],
  });
  await setup();
  const boxes = container.querySelectorAll<HTMLInputElement>(
    'input[type="checkbox"]',
  );
  expect(boxes[1].disabled).toBe(true);
  await act(async () => boxes[0].click());
  await act(async () => button("生成名单并预检").click());
  expect(container.textContent).toContain("账号重复");
  expect(button("确认整批创建").disabled).toBe(true);
  expect(container.textContent).toContain("查看本人课表");
});
it("prevents duplicate batch submissions and keeps credentials out of displayed results", async () => {
  vi.spyOn(api, "batchPreview").mockResolvedValue(checked);
  let finish!: (value: BatchCredentials) => void;
  const create = vi.spyOn(api, "createAccountBatch").mockImplementation(
    () =>
      new Promise((resolve) => {
        finish = resolve;
      }),
  );
  await setup();
  await act(async () =>
    container
      .querySelector<HTMLInputElement>('input[type="checkbox"]')
      ?.click(),
  );
  await act(async () => button("生成名单并预检").click());
  await act(async () => {
    const submit = button("确认整批创建");
    submit.click();
    submit.click();
  });
  expect(create).toHaveBeenCalledTimes(1);
  await act(async () =>
    finish({
      items: [],
      filename: "account-credentials.xlsx",
      content_type: "xlsx",
      file_base64: btoa("one-time-secret"),
    }),
  );
  expect(container.textContent).toContain("一键导出账号、临时密码和权限");
  expect(container.textContent).not.toContain("one-time-secret");
});
