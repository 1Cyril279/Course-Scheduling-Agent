import { useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  api,
  ApiProblem,
  type BatchCredentials,
  type BatchRow,
  type BatchPreview,
} from "../api/client";
import Dialog from "./AccountDialog";
import QueryError from "../components/QueryError";
import styles from "./AccountsPage.module.css";

export default function AccountBatchDialog({
  onClose,
  onCreated,
}: {
  onClose: () => void;
  onCreated: () => Promise<void>;
}) {
  const catalog = useQuery({
    queryKey: ["account-permissions"],
    queryFn: api.permissionCatalog,
  });
  const roles = useQuery({
    queryKey: ["account-roles"],
    queryFn: api.accountRoles,
  });
  const options = useQuery({
    queryKey: ["account-options"],
    queryFn: api.accountOptions,
  });
  const [mode, setMode] = useState<"teachers" | "file">("teachers");
  const [selected, setSelected] = useState<string[]>([]);
  const [search, setSearch] = useState("");
  const [rows, setRows] = useState<BatchRow[]>([]);
  const [preview, setPreview] = useState<BatchPreview | null>(null);
  const [result, setResult] = useState<BatchCredentials | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  const run = async (operation: () => Promise<void>) => {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    setError("");
    try {
      await operation();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "操作失败，请重试");
      if (
        reason instanceof ApiProblem &&
        Object.keys(reason.fieldErrors).length
      )
        setError(
          `${reason.message}：${Object.entries(reason.fieldErrors)
            .map(([row, errors]) => `第${row}行 ${errors.join("；")}`)
            .join("；")}`,
        );
      if (reason instanceof ApiProblem && reason.status === 409)
        setPreview(null);
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  };
  const check = async (values: BatchRow[]) => {
    const checked = await api.batchPreview(values);
    setRows(checked.rows.map((row) => row.data));
    setPreview(checked);
  };
  const update = (index: number, values: Partial<BatchRow>) => {
    setRows((current) =>
      current.map((row, position) =>
        position === index ? { ...row, ...values } : row,
      ),
    );
    setPreview(null);
  };
  const teacherRole = roles.data?.find(
    (role) => role.base_role === "teacher" && role.built_in && role.assignable,
  );
  const createTeachers = () =>
    run(async () => {
      const values: BatchRow[] = (options.data?.teachers ?? [])
        .filter((teacher) => selected.includes(teacher.id))
        .map((teacher) => ({
          username: /^[A-Za-z0-9_.@-]+$/.test(teacher.employee_no)
            ? `teacher_${teacher.employee_no}`
            : `teacher_${teacher.id.slice(0, 8)}`,
          display_name: teacher.name,
          role_id: teacherRole?.id,
          teacher_id: teacher.id,
          grade_scope: [],
          active: true,
        }));
      await check(values);
    });
  const download = () => {
    if (!result) return;
    const bytes = Uint8Array.from(atob(result.file_base64), (char) =>
      char.charCodeAt(0),
    );
    const url = URL.createObjectURL(
      new Blob([bytes], { type: result.content_type }),
    );
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = result.filename;
    anchor.click();
    URL.revokeObjectURL(url);
  };
  return (
    <Dialog
      title={result ? "批量账号创建成功" : "批量创建账号"}
      onClose={onClose}
      busy={busy}
      wide
    >
      <div className={styles.form}>
        {error && (
          <div className="error-banner" role="alert">
            {error}
          </div>
        )}
        {result ? (
          <>
            <p role="status">
              已创建 {result.items.length}{" "}
              个账号。临时密码仅本次可下载，关闭或刷新后无法找回。
            </p>
            <p>
              成员首次登录必须修改密码。凭据文件包含账号、临时密码、角色、实际权限和数据范围。
            </p>
            <button className="button button-primary" onClick={download}>
              一键导出账号、临时密码和权限（Excel）
            </button>
            <div className={styles.tableScroll}>
              <table className={`${styles.table} ${styles.batchTable}`}>
                <thead>
                  <tr>
                    <th>账号</th>
                    <th>姓名</th>
                    <th>角色</th>
                    <th>范围</th>
                  </tr>
                </thead>
                <tbody>
                  {result.items.map((item) => (
                    <tr key={item.user.id}>
                      <td>{item.user.username}</td>
                      <td>{item.user.display_name}</td>
                      <td>{item.user.role_name}</td>
                      <td>
                        {item.user.teacher_name ||
                          item.user.grade_scope.join("、") ||
                          "本校"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <button className="button button-secondary" onClick={onClose}>
              已保存，关闭结果
            </button>
          </>
        ) : (
          <>
            <p>
              每批最多 200
              个账号，先预检再整批创建。任一行失败时，不创建任何账号。
            </p>
            {roles.error || options.error ? (
              <QueryError
                error={roles.error ?? options.error}
                title="批量创建选项加载失败"
                onRetry={() => {
                  void roles.refetch();
                  void options.refetch();
                }}
              />
            ) : roles.isLoading || options.isLoading ? (
              <div className="skeleton" />
            ) : (
              <>
                <div className={styles.tabs}>
                  <button
                    disabled={busy}
                    aria-pressed={mode === "teachers"}
                    onClick={() => {
                      setMode("teachers");
                      setRows([]);
                      setPreview(null);
                    }}
                  >
                    勾选教师
                  </button>
                  <button
                    disabled={busy}
                    aria-pressed={mode === "file"}
                    onClick={() => {
                      setMode("file");
                      setRows([]);
                      setPreview(null);
                    }}
                  >
                    表格导入
                  </button>
                </div>
                {!rows.length && mode === "teachers" && (
                  <>
                    <label>
                      搜索教师
                      <input
                        aria-label="搜索批量教师"
                        value={search}
                        disabled={busy}
                        onChange={(event) => setSearch(event.target.value)}
                      />
                    </label>
                    {!teacherRole && (
                      <p>
                        当前权限不能分配内置教师角色，请通过表格选择可授予的自定义角色。
                      </p>
                    )}
                    <button
                      className="button button-secondary"
                      disabled={busy || !teacherRole}
                      onClick={() =>
                        setSelected(
                          (options.data?.teachers ?? [])
                            .filter(
                              (teacher) =>
                                !teacher.existing_account_username &&
                                `${teacher.name} ${teacher.employee_no}`.includes(
                                  search,
                                ),
                            )
                            .slice(0, 200)
                            .map((teacher) => teacher.id),
                        )
                      }
                    >
                      全选可开通教师（最多200人）
                    </button>
                    <fieldset className={styles.teacherPicker}>
                      <legend>选择教师（已选 {selected.length} 人）</legend>
                      {(options.data?.teachers ?? [])
                        .filter((teacher) =>
                          `${teacher.name} ${teacher.employee_no}`.includes(
                            search,
                          ),
                        )
                        .map((teacher) => (
                          <label key={teacher.id}>
                            <input
                              type="checkbox"
                              disabled={
                                busy ||
                                !teacherRole ||
                                Boolean(teacher.existing_account_username) ||
                                (selected.length >= 200 &&
                                  !selected.includes(teacher.id))
                              }
                              checked={selected.includes(teacher.id)}
                              onChange={(event) =>
                                setSelected((current) =>
                                  event.target.checked
                                    ? [...current, teacher.id]
                                    : current.filter((id) => id !== teacher.id),
                                )
                              }
                            />
                            {teacher.name} · {teacher.employee_no}
                            {teacher.existing_account_username && (
                              <small>
                                已开通：{teacher.existing_account_username}
                              </small>
                            )}
                          </label>
                        ))}
                      {!options.data?.teachers.length && (
                        <p>暂无可选择教师，请先建立教师档案或使用表格导入。</p>
                      )}
                    </fieldset>
                    <button
                      className="button button-primary"
                      disabled={busy || !selected.length || !teacherRole}
                      onClick={() => void createTeachers()}
                    >
                      生成名单并预检
                    </button>
                  </>
                )}
                {!rows.length && mode === "file" && (
                  <>
                    <a
                      className="button button-secondary"
                      href="/api/v1/users/batch/template"
                      download="account-template.xlsx"
                    >
                      下载账号导入模板
                    </a>
                    <label>
                      上传账号表格（xlsx，最多2MB）
                      <input
                        type="file"
                        aria-label="上传账号表格"
                        accept=".xlsx"
                        disabled={busy}
                        onChange={(event) => {
                          const file = event.target.files?.[0];
                          event.target.value = "";
                          if (file)
                            void run(async () => {
                              const checked = await api.batchPreviewFile(file);
                              setRows(checked.rows.map((row) => row.data));
                              setPreview(checked);
                            });
                        }}
                      />
                    </label>
                  </>
                )}
                {rows.length > 0 && (
                  <>
                    <div className={styles.tableScroll}>
                      <table className={`${styles.table} ${styles.batchTable}`}>
                        <thead>
                          <tr>
                            <th>行</th>
                            <th>账号</th>
                            <th>姓名</th>
                            <th>角色</th>
                            <th>年级（分号分隔）</th>
                            <th>教师工号</th>
                            <th>状态</th>
                            <th>实际权限</th>
                            <th>预检</th>
                          </tr>
                        </thead>
                        <tbody>
                          {rows.map((row, index) => (
                            <tr key={index}>
                              <td>{index + 1}</td>
                              <td>
                                <input
                                  aria-label={`第${index + 1}行账号`}
                                  value={row.username}
                                  disabled={busy}
                                  onChange={(event) =>
                                    update(index, {
                                      username: event.target.value,
                                    })
                                  }
                                />
                              </td>
                              <td>
                                <input
                                  aria-label={`第${index + 1}行姓名`}
                                  value={row.display_name}
                                  disabled={busy}
                                  onChange={(event) =>
                                    update(index, {
                                      display_name: event.target.value,
                                    })
                                  }
                                />
                              </td>
                              <td>
                                <select
                                  aria-label={`第${index + 1}行角色`}
                                  value={row.role_id ?? ""}
                                  disabled={busy}
                                  onChange={(event) =>
                                    update(index, {
                                      role_id: event.target.value,
                                      role_revision: null,
                                      role_name: null,
                                      grade_scope: [],
                                      teacher_id: null,
                                      teacher_employee_no: null,
                                    })
                                  }
                                >
                                  <option value="">
                                    {row.role_name ?? "请选择角色"}
                                  </option>
                                  {roles.data
                                    ?.filter((role) => role.assignable)
                                    .map((role) => (
                                      <option key={role.id} value={role.id}>
                                        {role.name}
                                      </option>
                                    ))}
                                </select>
                              </td>
                              <td>
                                <input
                                  aria-label={`第${index + 1}行年级`}
                                  value={row.grade_scope?.join(";") ?? ""}
                                  disabled={busy}
                                  onChange={(event) =>
                                    update(index, {
                                      grade_scope: event.target.value
                                        .replaceAll("；", ";")
                                        .split(";")
                                        .filter(Boolean),
                                    })
                                  }
                                />
                              </td>
                              <td>
                                <input
                                  aria-label={`第${index + 1}行教师工号`}
                                  value={
                                    row.teacher_employee_no ??
                                    options.data?.teachers.find(
                                      (teacher) =>
                                        teacher.id === row.teacher_id,
                                    )?.employee_no ??
                                    ""
                                  }
                                  disabled={busy}
                                  onChange={(event) =>
                                    update(index, {
                                      teacher_employee_no:
                                        event.target.value || null,
                                      teacher_id: null,
                                    })
                                  }
                                />
                              </td>
                              <td>
                                <select
                                  aria-label={`第${index + 1}行状态`}
                                  value={row.active === false ? "停用" : "启用"}
                                  disabled={busy}
                                  onChange={(event) =>
                                    update(index, {
                                      active: event.target.value === "启用",
                                      input_error: null,
                                    })
                                  }
                                >
                                  <option>启用</option>
                                  <option>停用</option>
                                </select>
                              </td>
                              <td>
                                {preview?.rows[index]?.permissions
                                  .map(
                                    (code) =>
                                      catalog.data?.permissions.find(
                                        (item) => item.code === code,
                                      )?.name ??
                                      (code === "*" ? "全部权限" : code),
                                  )
                                  .join("、") ?? "待预检"}
                              </td>
                              <td>
                                {preview
                                  ? Object.values(
                                      preview.rows[index]?.errors ?? {},
                                    ).join("；") || "通过"
                                  : "待重新预检"}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                    {preview && (
                      <p role="status">
                        {preview.valid
                          ? `预检通过，共 ${rows.length} 个账号。`
                          : "预检未通过，请修正错误后重新预检。"}
                      </p>
                    )}
                    <div className={styles.formActions}>
                      <button
                        className="button button-secondary"
                        disabled={busy}
                        onClick={() => {
                          setRows([]);
                          setPreview(null);
                        }}
                      >
                        重新选择
                      </button>
                      <button
                        className="button button-secondary"
                        disabled={busy}
                        onClick={() => void run(() => check(rows))}
                      >
                        重新预检
                      </button>
                      <button
                        className="button button-primary"
                        disabled={busy || !preview?.valid}
                        onClick={() =>
                          void run(async () => {
                            const created = await api.createAccountBatch(rows);
                            setResult(created);
                            setRows([]);
                            setPreview(null);
                            await onCreated();
                          })
                        }
                      >
                        {busy ? "正在处理…" : "确认整批创建"}
                      </button>
                    </div>
                  </>
                )}
              </>
            )}
          </>
        )}
      </div>
    </Dialog>
  );
}
