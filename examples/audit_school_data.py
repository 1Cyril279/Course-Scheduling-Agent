# -*- coding: utf-8 -*-
"""Independent integrity audit for the synthetic school data."""

from __future__ import annotations

import csv
import json
import math
import re
from collections import Counter, defaultdict
from pathlib import Path


BASE = Path(__file__).resolve().parent
SCHOOL = BASE / "school_data"
GRADES = ("高一", "高二", "高三")
ALLOWED_COMBOS = {
    "历史+政治+地理", "历史+政治+生物",
    "物理+化学+生物", "物理+化学+政治", "物理+化学+地理",
}
FLAG_TO_SUBJECT = {
    "physics_selected": "物理", "history_selected": "历史",
    "chemistry_selected": "化学", "biology_selected": "生物",
    "politics_selected": "政治", "geography_selected": "地理",
}
NON_EXAM_SUBJECTS = {"IT", "GT", "MUS", "ART"}
TITLE_SERVICE_MINIMUM = {
    "二级教师": 1, "一级教师": 8, "高级教师": 16,
}
SLOT_PATTERN = re.compile(r"^周[一二三四五]-[1-7]$")


def load(filename: str, folder: Path = SCHOOL) -> list[dict[str, str]]:
    path = folder / filename
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def check_selection(row: dict[str, str]) -> None:
    selected = [
        row["first_choice"], row["second_choice_1"], row["second_choice_2"],
    ]
    require(len(set(selected)) == 3, f"{row['student_no']} repeats a subject")
    flags = {subject for field, subject in FLAG_TO_SUBJECT.items() if row[field] == "1"}
    require(row["first_choice"] in {"物理", "历史"}, f"{row['student_no']} has invalid first choice")
    require(row["physics_selected"] != row["history_selected"], f"{row['student_no']} has conflicting direction flags")
    require(flags == set(selected), f"{row['student_no']} flags do not match chosen subjects")
    require(row["subject_combination"] == "+".join(selected), f"{row['student_no']} combination text is inconsistent")
    require(row["subject_combination"] in ALLOWED_COMBOS, f"{row['student_no']} has an unsupported combination")


def check_grade_ratios(students: list[dict[str, str]]) -> dict:
    summary = {}
    for grade in GRADES:
        rows = [row for row in students if row["grade"] == grade]
        counts = Counter(row["subject_combination"] for row in rows)
        physics_n = sum(row["physics_selected"] == "1" for row in rows)
        history_n = sum(row["history_selected"] == "1" for row in rows)
        physics_combo = counts["物理+化学+生物"]
        p_pol = counts["物理+化学+政治"]
        p_geo = counts["物理+化学+地理"]
        h_geo = counts["历史+政治+地理"]
        h_bio = counts["历史+政治+生物"]
        for label, numerator, denominator, low, high in (
            ("物化生", physics_combo, physics_n, 75, 82),
            ("物化政", p_pol, physics_n, 9, 14),
            ("物化地", p_geo, physics_n, 9, 14),
            ("历政地", h_geo, history_n, 90, 94),
            ("历政生", h_bio, history_n, 6, 10),
        ):
            percent = 100 * numerator / denominator
            require(low <= percent <= high, f"{grade} {label} proportion {percent:.1f}% is outside {low}-{high}%")
        summary[grade] = {
            "students": len(rows),
            "physics": physics_n,
            "history": history_n,
            "combinations": dict(counts),
        }
    return summary


def main() -> None:
    students = load("students.csv")
    teachers = load("teachers.csv")
    classes = load("admin_classes.csv")
    groups = load("teaching_classes.csv")
    memberships = load("teaching_class_memberships.csv")
    requirements = load("course_requirements.csv")
    rooms = load("rooms.csv")

    student_by_id = {row["student_no"]: row for row in students}
    teacher_by_id = {row["employee_no"]: row for row in teachers}
    class_by_name = {row["name"]: row for row in classes}
    group_by_name = {row["name"]: row for row in groups}
    room_by_name = {row["name"]: row for row in rooms}
    require(len(student_by_id) == len(students), "duplicate student number")
    require(len(teacher_by_id) == len(teachers), "duplicate teacher number")
    require(len(class_by_name) == len(classes) == 39, "expected 39 unique administrative classes")
    require(len(group_by_name) == len(groups), "duplicate teaching class name")
    require(len(room_by_name) == len(rooms), "duplicate room name")
    require(len(classes) == 39, "expected 13 classes in each of three grades")

    for row in students:
        check_selection(row)
        require(row["admin_class_name"] in class_by_name, f"missing class for {row['student_no']}")
        require(row["grade"] == row["admin_class_name"][:2], f"grade and class mismatch for {row['student_no']}")
        expected_art = "1" if row["student_type"] == "艺术生" else "0"
        require(row["art_student"] == expected_art, f"art type mismatch for {row['student_no']}")

    combo_summary = check_grade_ratios(students)
    actual_class_counts = Counter(row["admin_class_name"] for row in students)
    students_by_class: dict[str, list[dict[str, str]]] = defaultdict(list)
    for student in students:
        students_by_class[student["admin_class_name"]].append(student)
    dominant_by_grade: dict[str, list[int]] = defaultdict(list)
    for row in classes:
        require(row["grade"] in GRADES, f"invalid grade for {row['name']}")
        require(41 <= int(actual_class_counts[row["name"]]) <= 47, f"unexpected size for {row['name']}")
        require(int(row["student_count"]) == actual_class_counts[row["name"]], f"student_count mismatch for {row['name']}")
        require(row["fixed_room_name"] in room_by_name, f"missing fixed room for {row['name']}")
        require(row["head_teacher_no"] in teacher_by_id, f"missing homeroom teacher for {row['name']}")
        require(teacher_by_id[row["head_teacher_no"]]["head_teacher_class"] == row["name"], f"homeroom reference mismatch for {row['name']}")
        roster = students_by_class[row["name"]]
        require(len({student["first_choice"] for student in roster}) == 1, f"{row['name']} mixes physics and history tracks")
        combination_counts = Counter(student["subject_combination"] for student in roster)
        dominant_by_grade[row["grade"]].append(max(combination_counts.values()))
    heads = [row["head_teacher_no"] for row in classes]
    require(len(heads) == len(set(heads)) == 39, "each class must have one distinct homeroom teacher")
    for grade in GRADES:
        grade_students = [student for student in students if student["grade"] == grade]
        dominant_share = 100 * sum(dominant_by_grade[grade]) / len(grade_students)
        require(dominant_share >= 95, f"{grade} students are not clustered closely enough by selected combination ({dominant_share:.1f}%)")

    memberships_by_student: dict[str, list[dict[str, str]]] = defaultdict(list)
    members_by_group: dict[str, list[str]] = defaultdict(list)
    for row in memberships:
        require(row["student_no"] in student_by_id, f"unknown member {row['student_no']}")
        require(row["teaching_class_name"] in group_by_name, f"unknown group {row['teaching_class_name']}")
        memberships_by_student[row["student_no"]].append(row)
        members_by_group[row["teaching_class_name"]].append(row["student_no"])

    for student in students:
        rows = memberships_by_student[student["student_no"]]
        if student["grade"] == "高一":
            require(not rows, f"grade-one student unexpectedly has selected-course groups: {student['student_no']}")
            continue
        chosen_codes = {
            code for code, name in {
                "PHY": "物理", "HIST": "历史", "CHEM": "化学",
                "BIO": "生物", "POL": "政治", "GEO": "地理",
            }.items()
            if name in {
                student["first_choice"], student["second_choice_1"], student["second_choice_2"],
            }
        }
        actual = Counter(group_by_name[item["teaching_class_name"]]["subject_code"] for item in rows)
        require(set(actual) == chosen_codes and all(value == 1 for value in actual.values()), f"selected groups do not match {student['student_no']}")
        cohort_rosters = {
            frozenset(members_by_group[item["teaching_class_name"]]) for item in rows
        }
        require(len(cohort_rosters) == 1, f"selected-course groups do not share a cohort roster for {student['student_no']}")

    for group in groups:
        member_ids = members_by_group[group["name"]]
        require(1 <= len(member_ids) <= int(group["max_size"]) == 45, f"invalid group size for {group['name']}")
        require(len(member_ids) == len(set(member_ids)), f"duplicate membership in {group['name']}")
        require(group["teacher_no"] in teacher_by_id, f"missing group teacher for {group['name']}")
        require(group["room_name"] in room_by_name, f"missing group room for {group['name']}")
        teacher = teacher_by_id[group["teacher_no"]]
        require(teacher["grade"] == group["grade"] and teacher["subject_code"] == group["subject_code"], f"group teacher mismatch for {group['name']}")
        require(all(student_by_id[sid]["grade"] == group["grade"] for sid in member_ids), f"cross-grade group {group['name']}")
        require(group["admin_class_name"] in class_by_name, f"missing administrative class for {group['name']}")
        require(all(student_by_id[sid]["admin_class_name"] == group["admin_class_name"] for sid in member_ids), f"cross-class teaching group {group['name']}")

    teacher_load = Counter()
    room_load = Counter()
    class_load = Counter()
    group_load = Counter()
    requirement_keys = set()
    requirement_rows = {}
    for row in requirements:
        subject = row["subject_code"]
        teacher_id = row["teacher_no"]
        room_name = row["room_name"]
        target_type = row["target_type"]
        target_name = row["target_name"]
        lessons = int(row["weekly_lessons"])
        require(lessons > 0 and int(row["duration"]) == 1, f"invalid course load for {target_name}")
        require(teacher_id in teacher_by_id, f"unknown teacher in course requirement {teacher_id}")
        require(room_name in room_by_name, f"unknown room in course requirement {room_name}")
        teacher = teacher_by_id[teacher_id]
        require(teacher["subject_code"] == subject, f"subject mismatch in course requirement for {target_name}")
        require(teacher["grade"] == (target_name[:2] if target_type == "admin_class" else group_by_name[target_name]["grade"]), f"grade mismatch for requirement {target_name}")
        key = (subject, target_type, target_name)
        require(key not in requirement_keys, f"duplicate course requirement {key}")
        requirement_keys.add(key)
        requirement_rows[key] = row
        teacher_load[teacher_id] += lessons
        room_load[room_name] += lessons
        if target_type == "admin_class":
            require(target_name in class_by_name, f"unknown administrative target {target_name}")
            class_load[target_name] += lessons
        elif target_type == "teaching_class":
            require(target_name in group_by_name, f"unknown teaching target {target_name}")
            group_load[target_name] += lessons
        else:
            raise AssertionError(f"unsupported target type {target_type}")
        target_size = int(class_by_name[target_name]["student_count"]) if target_type == "admin_class" else len(members_by_group[target_name])
        require(int(room_by_name[room_name]["capacity"]) >= target_size, f"room too small for {target_name}")
    require(max(room_load.values(), default=0) <= 35, "a room exceeds the 35-period weekly schedule capacity")

    coverage_by_teacher_subject: dict[tuple[str, str], set[str]] = defaultdict(set)
    for row in requirements:
        if row["target_type"] == "admin_class":
            covered_students = {
                student["student_no"] for student in students_by_class[row["target_name"]]
            }
        else:
            covered_students = set(members_by_group[row["target_name"]])
        coverage_by_teacher_subject[row["teacher_no"], row["subject_code"]].update(covered_students)

    gaokao_codes = {"PHY", "CHEM", "BIO", "HIST", "POL", "GEO"}
    selection_codes = {
        "物理": "PHY", "化学": "CHEM", "生物": "BIO",
        "政治": "POL", "历史": "HIST", "地理": "GEO",
    }
    for cls in classes:
        roster = students_by_class[cls["name"]]
        teacher = teacher_by_id[cls["head_teacher_no"]]
        code = teacher["subject_code"]
        require(code in gaokao_codes, f"homeroom teacher for {cls['name']} does not teach a Gaokao subject")
        for student in roster:
            selected = {
                selection_codes[student[field]]
                for field in ("first_choice", "second_choice_1", "second_choice_2")
            }
            require(code in selected, f"homeroom subject {code} is not selected by {student['student_no']}")
        covered = coverage_by_teacher_subject[teacher["employee_no"], code]
        require({student["student_no"] for student in roster} <= covered, f"homeroom teacher does not teach {code} to every student in {cls['name']}")

    require(len(requirement_rows) == len(requirements), "duplicate requirement identity")
    for teacher in teachers:
        teacher_id = teacher["employee_no"]
        require(teacher["professional_title"] in TITLE_SERVICE_MINIMUM, f"unknown professional title for {teacher_id}")
        require(int(teacher["years_of_service"]) >= TITLE_SERVICE_MINIMUM[teacher["professional_title"]], f"service years do not fit title for {teacher_id}")
        require(teacher["employment_status"] == "在职", f"unexpected employment status for {teacher_id}")
        require(int(teacher["weekly_capacity"]) >= teacher_load[teacher_id], f"teacher capacity too low for {teacher_id}")
        require(int(teacher["declared_weekly_periods"]) == teacher_load[teacher_id], f"declared load mismatch for {teacher_id}")
        refs = set(filter(None, teacher["teaching_class_refs"].split(";")))
        actual_refs = {
            row["target_name"] for row in requirements
            if row["teacher_no"] == teacher_id
        }
        require(refs == actual_refs, f"teaching class references mismatch for {teacher_id}")
        if teacher["head_teacher_class"]:
            require(teacher["position"].find("班主任") >= 0, f"missing homeroom role for {teacher_id}")
        if teacher["unavailable_slots"]:
            require(all(SLOT_PATTERN.match(slot) for slot in teacher["unavailable_slots"].split(";")), f"invalid unavailable slot for {teacher_id}")
        if teacher["preferred_slots"]:
            require(all(SLOT_PATTERN.match(slot) for slot in teacher["preferred_slots"].split(";")), f"invalid preferred slot for {teacher_id}")

    for group in groups:
        key = (group["subject_code"], "teaching_class", group["name"])
        require(group_load[group["name"]] == int(group["weekly_lessons"]), f"group load mismatch for {group['name']}")
        require(key in requirement_rows, f"missing group requirement for {group['name']}")
    for cls in classes:
        require(class_load[cls["name"]] == (35 if cls["grade"] == "高一" else 20 if cls["grade"] == "高二" else 17), f"common-course load mismatch for {cls['name']}")

    for grade in GRADES:
        grade_subjects = {
            row["subject_code"] for row in requirements
            if row["target_name"].startswith(grade)
        }
        if grade == "高一":
            required = {"PHY", "CHEM", "BIO", "HIST", "POL", "GEO"}
            require(required <= grade_subjects, "grade one is missing common subject-choice subjects")
        if grade == "高三":
            require(not grade_subjects.intersection(NON_EXAM_SUBJECTS), "grade three includes a non-exam subject outside PE")
            require("PE" in grade_subjects, "grade three must retain PE")
        if grade == "高二":
            require(grade_subjects.intersection(NON_EXAM_SUBJECTS) == {"IT", "GT", "ART"}, "grade two non-exam course set differs from the plan")

    # The student's complete week includes class-based courses plus their three selected groups.
    student_hours = Counter()
    for student in students:
        student_hours[student["student_no"]] = class_load[student["admin_class_name"]]
    for membership in memberships:
        group = group_by_name[membership["teaching_class_name"]]
        student_hours[membership["student_no"]] += int(group["weekly_lessons"])
    require(set(student_hours.values()) == {35}, "every student must have exactly 35 weekly periods")

    print(json.dumps({
        "students": len(students),
        "teachers": len(teachers),
        "administrative_classes": len(classes),
        "teaching_classes": len(groups),
        "memberships": len(memberships),
        "course_requirements": len(requirements),
        "rooms": len(rooms),
        "max_room_weekly_periods": max(room_load.values(), default=0),
        "class_dominant_combination_share_percent": {
            grade: round(100 * sum(dominant_by_grade[grade]) / sum(
                len(students_by_class[cls["name"]]) for cls in classes if cls["grade"] == grade
            ), 2)
            for grade in GRADES
        },
        "weekly_periods_per_student": [min(student_hours.values()), max(student_hours.values())],
        "teacher_unavailable_count": sum(bool(row["unavailable_slots"]) for row in teachers),
        "grade_summary": combo_summary,
        "result": "PASS",
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
