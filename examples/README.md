# Synthetic school data

The seven UTF-8 CSV files in `school_data/` model a fictional Chinese high school. Names, roster numbers, rooms and teaching assignments are synthetic. These files are fixtures for import fidelity, browser tests and scheduling experiments.

| File | Records |
| --- | ---: |
| `admin_classes.csv` | 39 |
| `students.csv` | 1,761 |
| `teachers.csv` | 112 |
| `rooms.csv` | 76 |
| `teaching_classes.csv` | 135 |
| `teaching_class_memberships.csv` | 3,528 |
| `course_requirements.csv` | 460 |

From the repository root, run the structural audit and an isolated import check.

```sh
python3 examples/audit_school_data.py
.venv/bin/python -m scripts.verify_full_school --imports-only
```

Omit `--imports-only` to also run full-school scheduling. This uses an isolated database and saves its reports under `output/full-school-acceptance/`. The benchmark measures behavior on synthetic input. A feasible solver status represents a valid candidate within the modeled constraints and may leave soft preferences unmet.
