"""Deterministic SQLite task generator with reference SQL and perturbed snapshots."""

from __future__ import annotations

from dataclasses import dataclass
import random
import sqlite3
from typing import Callable


@dataclass(frozen=True)
class SQLTask:
    """A single verifiable text-to-SQL task with primary and counterfactual DB SQL."""

    seed: int
    domain: str
    template_id: str
    difficulty: str
    question: str
    expected_columns: tuple[str, ...]
    require_order: bool
    schema_sql: str
    seed_data_sql: str
    perturbed_data_sql: str
    reference_sql: str
    required_tables: tuple[str, ...]


def _exec_script_in_memory(schema_sql: str, data_sql: str) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.executescript(schema_sql)
    conn.executescript(data_sql)
    return conn


# ---------------------------------------------------------------------------
# Domain 1: E-commerce (customers, products, orders, order_items)
# ---------------------------------------------------------------------------
_ECOM_SCHEMA = """
CREATE TABLE customers (
    customer_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    city TEXT NOT NULL,
    tier TEXT NOT NULL
);
CREATE TABLE products (
    product_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    unit_price REAL NOT NULL
);
CREATE TABLE orders (
    order_id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL,
    order_date TEXT NOT NULL,
    status TEXT NOT NULL,
    FOREIGN KEY (customer_id) REFERENCES customers(customer_id)
);
CREATE TABLE order_items (
    item_id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL,
    product_id INTEGER NOT NULL,
    quantity INTEGER NOT NULL,
    FOREIGN KEY (order_id) REFERENCES orders(order_id),
    FOREIGN KEY (product_id) REFERENCES products(product_id)
);
"""


def _build_ecom_data(rng: random.Random) -> str:
    cities = ["Hanoi", "Da Nang", "Ho Chi Minh", "Hue"]
    tiers = ["standard", "gold", "platinum"]
    names = ["An", "Binh", "Chi", "Dung", "Giang", "Hoa", "Khanh", "Linh"]
    prod_specs = [
        ("USB-C Hub", "electronics", 25.0),
        ("Mechanical Keyboard", "electronics", 80.0),
        ("Desk Lamp", "home", 35.0),
        ("Notebook Pack", "stationery", 12.0),
        ("Monitor Stand", "home", 45.0),
        ("Wireless Mouse", "electronics", 30.0),
    ]
    lines: list[str] = []
    for cid, cname in enumerate(names, start=1):
        city = rng.choice(cities)
        tier = rng.choice(tiers)
        lines.append(
            f"INSERT INTO customers VALUES ({cid}, '{cname}', '{city}', '{tier}');"
        )
    for pid, (pname, cat, base_p) in enumerate(prod_specs, start=1):
        price = round(base_p + rng.choice([0.0, 5.0, 10.0]), 2)
        lines.append(
            f"INSERT INTO products VALUES ({pid}, '{pname}', '{cat}', {price});"
        )

    statuses = ["completed", "completed", "completed", "cancelled", "pending"]
    oid = 1
    item_id = 1
    # Leave customer 8 (Linh) with either 0 completed orders or no orders for LEFT JOIN coverage
    active_customers = list(range(1, 8))
    for cid in active_customers:
        n_orders = rng.randint(1, 3)
        for _ in range(n_orders):
            month = rng.randint(1, 6)
            day = rng.randint(1, 28)
            status = rng.choice(statuses)
            lines.append(
                f"INSERT INTO orders VALUES ({oid}, {cid}, '2026-{month:02d}-{day:02d}', '{status}');"
            )
            chosen_pids = rng.sample(range(1, len(prod_specs) + 1), k=rng.randint(1, 3))
            for pid in chosen_pids:
                qty = rng.randint(1, 4)
                lines.append(
                    f"INSERT INTO order_items VALUES ({item_id}, {oid}, {pid}, {qty});"
                )
                item_id += 1
            oid += 1
    # Give customer 8 a single cancelled order so LEFT JOIN on completed orders is non-trivial
    lines.append(f"INSERT INTO orders VALUES ({oid}, 8, '2026-02-14', 'cancelled');")
    lines.append(f"INSERT INTO order_items VALUES ({item_id}, {oid}, 1, 2);")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Domain 2: University (students, courses, enrollments)
# ---------------------------------------------------------------------------
_UNI_SCHEMA = """
CREATE TABLE students (
    student_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    major TEXT NOT NULL,
    year INTEGER NOT NULL
);
CREATE TABLE courses (
    course_id INTEGER PRIMARY KEY,
    code TEXT NOT NULL,
    department TEXT NOT NULL,
    credits INTEGER NOT NULL
);
CREATE TABLE enrollments (
    enrollment_id INTEGER PRIMARY KEY,
    student_id INTEGER NOT NULL,
    course_id INTEGER NOT NULL,
    score REAL NOT NULL,
    semester TEXT NOT NULL,
    FOREIGN KEY (student_id) REFERENCES students(student_id),
    FOREIGN KEY (course_id) REFERENCES courses(course_id)
);
"""


def _build_uni_data(rng: random.Random) -> str:
    majors = ["CS", "Math", "Physics", "Economics"]
    snames = ["Minh", "Nam", "Phuong", "Quynh", "Son", "Thao", "Uyen", "Viet"]
    course_specs = [
        ("CS101", "CS", 4),
        ("CS202", "CS", 3),
        ("MA101", "Math", 4),
        ("PH105", "Physics", 3),
        ("EC110", "Economics", 3),
    ]
    lines: list[str] = []
    for sid, sname in enumerate(snames, start=1):
        major = rng.choice(majors)
        year = rng.randint(1, 4)
        lines.append(
            f"INSERT INTO students VALUES ({sid}, '{sname}', '{major}', {year});"
        )
    for cid, (code, dept, cred) in enumerate(course_specs, start=1):
        lines.append(
            f"INSERT INTO courses VALUES ({cid}, '{code}', '{dept}', {cred});"
        )
    eid = 1
    semesters = ["2025-Fall", "2026-Spring"]
    # Leave student 8 with 0 enrollments in 2026-Spring for LEFT JOIN / NOT EXISTS queries
    for sid in range(1, 8):
        cids = rng.sample(range(1, len(course_specs) + 1), k=rng.randint(2, 4))
        for cid in cids:
            score = round(rng.uniform(4.5, 9.8), 1)
            sem = rng.choice(semesters)
            lines.append(
                f"INSERT INTO enrollments VALUES ({eid}, {sid}, {cid}, {score}, '{sem}');"
            )
            eid += 1
    lines.append(
        f"INSERT INTO enrollments VALUES ({eid}, 8, 1, 7.5, '2025-Fall');"
    )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Domain 3: Library (books, members, loans)
# ---------------------------------------------------------------------------
_LIB_SCHEMA = """
CREATE TABLE books (
    book_id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    genre TEXT NOT NULL,
    copies INTEGER NOT NULL
);
CREATE TABLE members (
    member_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    membership TEXT NOT NULL
);
CREATE TABLE loans (
    loan_id INTEGER PRIMARY KEY,
    book_id INTEGER NOT NULL,
    member_id INTEGER NOT NULL,
    days_kept INTEGER NOT NULL,
    returned INTEGER NOT NULL,
    FOREIGN KEY (book_id) REFERENCES books(book_id),
    FOREIGN KEY (member_id) REFERENCES members(member_id)
);
"""


def _build_lib_data(rng: random.Random) -> str:
    book_specs = [
        ("Clean Code", "tech", 3),
        ("Database Internals", "tech", 2),
        ("Dune", "scifi", 4),
        ("Foundation", "scifi", 2),
        ("Sapiens", "history", 3),
        ("Algorithms", "tech", 2),
    ]
    mnames = ["Anh", "Bao", "Cuong", "Dao", "Hai", "Kien", "Mai"]
    mships = ["basic", "plus"]
    lines: list[str] = []
    for bid, (title, genre, copies) in enumerate(book_specs, start=1):
        lines.append(
            f"INSERT INTO books VALUES ({bid}, '{title}', '{genre}', {copies});"
        )
    for mid, mname in enumerate(mnames, start=1):
        ms = rng.choice(mships)
        lines.append(
            f"INSERT INTO members VALUES ({mid}, '{mname}', '{ms}');"
        )
    lid = 1
    for mid in range(1, 7):
        bids = rng.sample(range(1, len(book_specs) + 1), k=rng.randint(1, 3))
        for bid in bids:
            days = rng.randint(3, 30)
            ret = rng.choice([0, 1, 1])
            lines.append(
                f"INSERT INTO loans VALUES ({lid}, {bid}, {mid}, {days}, {ret});"
            )
            lid += 1
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Task Templates
# ---------------------------------------------------------------------------
TaskBuilder = Callable[[random.Random], SQLTask]


def _make_task_templates() -> list[tuple[str, str, Callable[[int, random.Random], SQLTask]]]:
    templates: list[tuple[str, str, Callable[[int, random.Random], SQLTask]]] = []

    # 1. Easy - Ecom filter + count
    def ecom_city_count(seed: int, rng: random.Random) -> SQLTask:
        city = rng.choice(["Hanoi", "Da Nang", "Ho Chi Minh", "Hue"])
        return SQLTask(
            seed=seed,
            domain="ecommerce",
            template_id="ecom_city_count",
            difficulty="easy",
            question=f"How many customers live in '{city}'? Return 1 column: (customer_count).",
            expected_columns=("customer_count",),
            require_order=False,
            schema_sql=_ECOM_SCHEMA,
            seed_data_sql=_build_ecom_data(rng),
            perturbed_data_sql=_build_ecom_data(random.Random(seed + 10_000)),
            reference_sql=f"SELECT COUNT(*) AS customer_count FROM customers WHERE city = '{city}';",
            required_tables=("customers",),
        )

    templates.append(("ecom_city_count", "easy", ecom_city_count))

    # 2. Easy - Products above price threshold ordered
    def ecom_expensive_products(seed: int, rng: random.Random) -> SQLTask:
        cat = rng.choice(["electronics", "home"])
        thresh = rng.choice([30, 35, 40])
        return SQLTask(
            seed=seed,
            domain="ecommerce",
            template_id="ecom_expensive_products",
            difficulty="easy",
            question=(
                f"List the names and unit prices of products in category '{cat}' "
                f"with unit_price >= {thresh}, sorted by unit_price DESC, name ASC. "
                "Return columns: (name, unit_price)."
            ),
            expected_columns=("name", "unit_price"),
            require_order=True,
            schema_sql=_ECOM_SCHEMA,
            seed_data_sql=_build_ecom_data(rng),
            perturbed_data_sql=_build_ecom_data(random.Random(seed + 10_000)),
            reference_sql=(
                "SELECT name, unit_price FROM products "
                f"WHERE category = '{cat}' AND unit_price >= {thresh} "
                "ORDER BY unit_price DESC, name ASC;"
            ),
            required_tables=("products",),
        )

    templates.append(("ecom_expensive_products", "easy", ecom_expensive_products))

    # 3. Medium - Top customers by completed spend
    def ecom_top_customers(seed: int, rng: random.Random) -> SQLTask:
        top_k = rng.choice([2, 3])
        return SQLTask(
            seed=seed,
            domain="ecommerce",
            template_id="ecom_top_customers",
            difficulty="medium",
            question=(
                f"Find the top {top_k} customers by total spending on 'completed' orders. "
                "Total spending is SUM(quantity * unit_price). "
                "Sort by total_spent DESC, customer name ASC. "
                "Return columns: (name, total_spent)."
            ),
            expected_columns=("name", "total_spent"),
            require_order=True,
            schema_sql=_ECOM_SCHEMA,
            seed_data_sql=_build_ecom_data(rng),
            perturbed_data_sql=_build_ecom_data(random.Random(seed + 10_000)),
            reference_sql=(
                "SELECT c.name, ROUND(SUM(oi.quantity * p.unit_price), 2) AS total_spent "
                "FROM customers c "
                "JOIN orders o ON o.customer_id = c.customer_id "
                "JOIN order_items oi ON oi.order_id = o.order_id "
                "JOIN products p ON p.product_id = oi.product_id "
                "WHERE o.status = 'completed' "
                "GROUP BY c.customer_id, c.name "
                f"ORDER BY total_spent DESC, c.name ASC LIMIT {top_k};"
            ),
            required_tables=("customers", "orders", "order_items", "products"),
        )

    templates.append(("ecom_top_customers", "medium", ecom_top_customers))

    # 4. Medium - Category revenue aggregation with HAVING
    def ecom_category_revenue(seed: int, rng: random.Random) -> SQLTask:
        min_units = rng.choice([4, 6])
        return SQLTask(
            seed=seed,
            domain="ecommerce",
            template_id="ecom_category_revenue",
            difficulty="medium",
            question=(
                "For each product category, compute total units sold across non-cancelled orders "
                f"(status != 'cancelled') and keep only categories with total_units >= {min_units}. "
                "Sort by total_units DESC, category ASC. Return columns: (category, total_units)."
            ),
            expected_columns=("category", "total_units"),
            require_order=True,
            schema_sql=_ECOM_SCHEMA,
            seed_data_sql=_build_ecom_data(rng),
            perturbed_data_sql=_build_ecom_data(random.Random(seed + 10_000)),
            reference_sql=(
                "SELECT p.category, SUM(oi.quantity) AS total_units "
                "FROM products p "
                "JOIN order_items oi ON oi.product_id = p.product_id "
                "JOIN orders o ON o.order_id = oi.order_id "
                "WHERE o.status != 'cancelled' "
                "GROUP BY p.category "
                f"HAVING SUM(oi.quantity) >= {min_units} "
                "ORDER BY total_units DESC, p.category ASC;"
            ),
            required_tables=("products", "order_items", "orders"),
        )

    templates.append(("ecom_category_revenue", "medium", ecom_category_revenue))

    # 5. Hard - LEFT JOIN with status filter in ON clause (classic SQL trap)
    def ecom_all_customers_completed_count(seed: int, rng: random.Random) -> SQLTask:
        return SQLTask(
            seed=seed,
            domain="ecommerce",
            template_id="ecom_all_customers_completed_count",
            difficulty="hard",
            question=(
                "List EVERY customer (including those with 0 completed orders) and the count of their "
                "'completed' orders. Sort by completed_orders DESC, name ASC. "
                "Return columns: (name, completed_orders)."
            ),
            expected_columns=("name", "completed_orders"),
            require_order=True,
            schema_sql=_ECOM_SCHEMA,
            seed_data_sql=_build_ecom_data(rng),
            perturbed_data_sql=_build_ecom_data(random.Random(seed + 10_000)),
            reference_sql=(
                "SELECT c.name, COUNT(o.order_id) AS completed_orders "
                "FROM customers c "
                "LEFT JOIN orders o ON o.customer_id = c.customer_id AND o.status = 'completed' "
                "GROUP BY c.customer_id, c.name "
                "ORDER BY completed_orders DESC, c.name ASC;"
            ),
            required_tables=("customers", "orders"),
        )

    templates.append(("ecom_all_customers_completed_count", "hard", ecom_all_customers_completed_count))

    # 6. Easy - University student filter
    def uni_major_count(seed: int, rng: random.Random) -> SQLTask:
        major = rng.choice(["CS", "Math", "Physics", "Economics"])
        return SQLTask(
            seed=seed,
            domain="university",
            template_id="uni_major_count",
            difficulty="easy",
            question=f"Count how many students have major = '{major}'. Return 1 column: (student_count).",
            expected_columns=("student_count",),
            require_order=False,
            schema_sql=_UNI_SCHEMA,
            seed_data_sql=_build_uni_data(rng),
            perturbed_data_sql=_build_uni_data(random.Random(seed + 10_000)),
            reference_sql=f"SELECT COUNT(*) AS student_count FROM students WHERE major = '{major}';",
            required_tables=("students",),
        )

    templates.append(("uni_major_count", "easy", uni_major_count))

    # 7. Medium - Course average score with ROUND
    def uni_course_avg_score(seed: int, rng: random.Random) -> SQLTask:
        sem = rng.choice(["2025-Fall", "2026-Spring"])
        return SQLTask(
            seed=seed,
            domain="university",
            template_id="uni_course_avg_score",
            difficulty="medium",
            question=(
                f"For semester '{sem}', compute the average score (rounded to 2 decimal places) "
                "for each course that has at least 1 enrollment in that semester. "
                "Sort by avg_score DESC, code ASC. Return columns: (code, avg_score)."
            ),
            expected_columns=("code", "avg_score"),
            require_order=True,
            schema_sql=_UNI_SCHEMA,
            seed_data_sql=_build_uni_data(rng),
            perturbed_data_sql=_build_uni_data(random.Random(seed + 10_000)),
            reference_sql=(
                "SELECT c.code, ROUND(AVG(e.score), 2) AS avg_score "
                "FROM courses c "
                "JOIN enrollments e ON e.course_id = c.course_id "
                f"WHERE e.semester = '{sem}' "
                "GROUP BY c.course_id, c.code "
                "ORDER BY avg_score DESC, c.code ASC;"
            ),
            required_tables=("courses", "enrollments"),
        )

    templates.append(("uni_course_avg_score", "medium", uni_course_avg_score))

    # 8. Hard - Students above overall average score (subquery)
    def uni_above_overall_avg(seed: int, rng: random.Random) -> SQLTask:
        return SQLTask(
            seed=seed,
            domain="university",
            template_id="uni_above_overall_avg",
            difficulty="hard",
            question=(
                "Find students whose personal average score across all their enrollments is strictly "
                "greater than the overall average score of all rows in enrollments. "
                "Return columns: (name, student_avg) where student_avg is rounded to 2 decimals, "
                "sorted by student_avg DESC, name ASC."
            ),
            expected_columns=("name", "student_avg"),
            require_order=True,
            schema_sql=_UNI_SCHEMA,
            seed_data_sql=_build_uni_data(rng),
            perturbed_data_sql=_build_uni_data(random.Random(seed + 10_000)),
            reference_sql=(
                "SELECT s.name, ROUND(AVG(e.score), 2) AS student_avg "
                "FROM students s "
                "JOIN enrollments e ON e.student_id = s.student_id "
                "GROUP BY s.student_id, s.name "
                "HAVING AVG(e.score) > (SELECT AVG(score) FROM enrollments) "
                "ORDER BY student_avg DESC, s.name ASC;"
            ),
            required_tables=("students", "enrollments"),
        )

    templates.append(("uni_above_overall_avg", "hard", uni_above_overall_avg))

    # 9. Hard - Students NOT enrolled in 2026-Spring
    def uni_not_enrolled_spring(seed: int, rng: random.Random) -> SQLTask:
        return SQLTask(
            seed=seed,
            domain="university",
            template_id="uni_not_enrolled_spring",
            difficulty="hard",
            question=(
                "Find the names of all students who have NO enrollments in semester '2026-Spring'. "
                "Sort by name ASC. Return 1 column: (name)."
            ),
            expected_columns=("name",),
            require_order=True,
            schema_sql=_UNI_SCHEMA,
            seed_data_sql=_build_uni_data(rng),
            perturbed_data_sql=_build_uni_data(random.Random(seed + 10_000)),
            reference_sql=(
                "SELECT s.name FROM students s "
                "WHERE NOT EXISTS ("
                "  SELECT 1 FROM enrollments e "
                "  WHERE e.student_id = s.student_id AND e.semester = '2026-Spring'"
                ") ORDER BY s.name ASC;"
            ),
            required_tables=("students", "enrollments"),
        )

    templates.append(("uni_not_enrolled_spring", "hard", uni_not_enrolled_spring))

    # 10. Medium - Library unreturned loans by member
    def lib_unreturned_by_member(seed: int, rng: random.Random) -> SQLTask:
        return SQLTask(
            seed=seed,
            domain="library",
            template_id="lib_unreturned_by_member",
            difficulty="medium",
            question=(
                "List each member who currently has at least 1 unreturned loan (returned = 0), "
                "along with their count of unreturned loans. "
                "Sort by unreturned_count DESC, name ASC. Return columns: (name, unreturned_count)."
            ),
            expected_columns=("name", "unreturned_count"),
            require_order=True,
            schema_sql=_LIB_SCHEMA,
            seed_data_sql=_build_lib_data(rng),
            perturbed_data_sql=_build_lib_data(random.Random(seed + 10_000)),
            reference_sql=(
                "SELECT m.name, COUNT(l.loan_id) AS unreturned_count "
                "FROM members m "
                "JOIN loans l ON l.member_id = m.member_id "
                "WHERE l.returned = 0 "
                "GROUP BY m.member_id, m.name "
                "ORDER BY unreturned_count DESC, m.name ASC;"
            ),
            required_tables=("members", "loans"),
        )

    templates.append(("lib_unreturned_by_member", "medium", lib_unreturned_by_member))

    # 11. Hard - Library available copies per book (copies - active unreturned loans)
    def lib_available_copies(seed: int, rng: random.Random) -> SQLTask:
        return SQLTask(
            seed=seed,
            domain="library",
            template_id="lib_available_copies",
            difficulty="hard",
            question=(
                "For EVERY book in the library, compute available_copies = copies - count of unreturned loans (returned = 0). "
                "Sort by available_copies DESC, title ASC. Return columns: (title, available_copies)."
            ),
            expected_columns=("title", "available_copies"),
            require_order=True,
            schema_sql=_LIB_SCHEMA,
            seed_data_sql=_build_lib_data(rng),
            perturbed_data_sql=_build_lib_data(random.Random(seed + 10_000)),
            reference_sql=(
                "SELECT b.title, b.copies - COUNT(l.loan_id) AS available_copies "
                "FROM books b "
                "LEFT JOIN loans l ON l.book_id = b.book_id AND l.returned = 0 "
                "GROUP BY b.book_id, b.title, b.copies "
                "ORDER BY available_copies DESC, b.title ASC;"
            ),
            required_tables=("books", "loans"),
        )

    templates.append(("lib_available_copies", "hard", lib_available_copies))

    return templates


TASK_TEMPLATES = _make_task_templates()


def generate_task(seed: int) -> SQLTask:
    """Deterministically build a SQLTask from an integer seed."""
    rng = random.Random(seed)
    idx = seed % len(TASK_TEMPLATES)
    _, _, builder = TASK_TEMPLATES[idx]
    return builder(seed, rng)


def verify_task_solvable(task: SQLTask) -> tuple[bool, int]:
    """Verify reference_sql executes cleanly on both primary and perturbed DBs."""
    for data_sql in (task.seed_data_sql, task.perturbed_data_sql):
        conn = _exec_script_in_memory(task.schema_sql, data_sql)
        try:
            rows = conn.execute(task.reference_sql).fetchall()
        finally:
            conn.close()
    conn = _exec_script_in_memory(task.schema_sql, task.seed_data_sql)
    try:
        rows = conn.execute(task.reference_sql).fetchall()
        return True, len(rows)
    finally:
        conn.close()
