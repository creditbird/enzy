"""Random statements over examples/sql/schema.sql, and broken copies of them.

A statement is a list of lines. A broken statement also says which line (index
in that list) holds the mistake.
"""
import random
import re

# table -> [(column, type, nullable, has default)]
SCHEMA = {
    "authors": [("id", "int", False, False), ("name", "text", False, False),
                ("bio", "text", True, False), ("active", "bool", False, True)],
    "books": [("id", "int", False, False), ("author_id", "int", False, False),
              ("title", "text", False, False), ("price", "int", False, False),
              ("rating", "float", True, False), ("note", "text", True, False)],
    "tags": [("id", "int", False, False), ("label", "text", False, False)],
    "book_tags": [("book_id", "int", False, False), ("tag_id", "int", False, False)],
}
JOINS = [("books", "author_id", "authors", "id"), ("book_tags", "book_id", "books", "id"),
         ("book_tags", "tag_id", "tags", "id")]
LITERALS = {"int": ["0", "1", "42", "-7", "2147483647"], "float": ["1.5", "-0.25", "3.0"],
            "text": ["'x'", "'it''s'", "''", "'$1 ; --'"], "bool": ["TRUE", "FALSE"]}


class Gen:
    def __init__(self, seed):
        self.r = random.Random(seed)
        self.params = 0

    def param(self):
        self.params += 1
        return "$%d" % self.params

    def value(self, kind):
        return self.param() if self.r.random() < 0.6 else self.r.choice(LITERALS[kind])

    def predicate(self, ref, kind, nullable):
        r = self.r
        forms = ["eq", "ne", "null"]
        if kind in ("int", "float"):
            forms += ["lt", "ge", "between", "in"]
        if kind == "text":
            forms += ["lt", "like", "in"]
        f = r.choice(forms)
        if f == "eq":
            return "%s = %s" % (ref, self.value(kind))
        if f == "ne":
            return "%s <> %s" % (ref, self.value(kind))
        if f == "lt":
            return "%s < %s" % (ref, self.value(kind))
        if f == "ge":
            return "%s >= %s" % (ref, self.value(kind))
        if f == "between":
            return "%s BETWEEN %s AND %s" % (ref, self.value(kind), self.value(kind))
        if f == "in":
            return "%s IN (%s, %s)" % (ref, self.value(kind), self.value(kind))
        if f == "like":
            return "%s LIKE %s" % (ref, self.value(kind))
        return "%s IS %sNULL" % (ref, r.choice(["", "NOT "]))

    def where(self, cols, lines, least=0):
        n = self.r.randint(least, 3)
        for i in range(n):
            ref, kind, nullable = self.r.choice(cols)
            pred = self.predicate(ref, kind, nullable)
            if self.r.random() < 0.15:
                pred = "NOT (%s)" % pred
            lines.append(("WHERE " if i == 0 else "  %s " % self.r.choice(["AND", "OR"])) + pred)

    def select(self):
        r = self.r
        if r.random() < 0.5:
            base, fk, other, key = r.choice(JOINS)
            left = r.random() < 0.4
            sources = [("a", base), ("b", other)]
            join = "%s %s b ON b.%s = a.%s" % (r.choice(["LEFT JOIN"] if left else ["JOIN", "INNER JOIN"]),
                                               other, key, fk)
        else:
            sources = [("a", r.choice(list(SCHEMA)))]
            join, left = None, False
        cols = [("%s.%s" % (al, c), k, n or (left and al == "b"))
                for al, t in sources for c, k, n, _ in SCHEMA[t]]
        picked = r.sample(cols, r.randint(1, min(5, len(cols))))
        items = ["%s AS c%d" % (ref, i) for i, (ref, _, _) in enumerate(picked)]
        lines = ["SELECT " + items[0] + ("," if len(items) > 1 else "")]
        lines += ["  " + it + ("," if i < len(items) - 2 else "") for i, it in enumerate(items[1:])]
        lines.append("FROM %s a" % sources[0][1])
        if join:
            lines.append(join)
        self.where(cols, lines)
        lines.append("ORDER BY %s%s" % (r.choice(picked)[0], r.choice(["", " DESC", " ASC"])))
        if r.random() < 0.4:
            lines.append("LIMIT %s" % self.value_int())
            if r.random() < 0.5:
                lines.append("OFFSET %s" % self.value_int())
        return "many", lines

    def value_int(self):
        return self.param() if self.r.random() < 0.6 else str(self.r.randint(0, 9))

    def aggregate(self):
        r = self.r
        table = r.choice(list(SCHEMA))
        cols = [(c, k, n) for c, k, n, _ in SCHEMA[table]]
        key = r.choice(cols)
        aggs = ["count(*) AS total"]
        for i, (c, k, _) in enumerate(r.sample(cols, r.randint(1, len(cols)))):
            fns = ["count"] if k == "bool" else ["count", "min", "max"]
            if k == "int":
                fns += ["sum"]
            aggs.append("%s(%s) AS v%d" % (r.choice(fns), c, i))
        lines = ["SELECT %s AS k," % key[0]]
        lines += ["  " + a + ("," if i < len(aggs) - 1 else "") for i, a in enumerate(aggs)]
        lines.append("FROM %s" % table)
        self.where(cols, lines)
        lines.append("GROUP BY %s" % key[0])
        if r.random() < 0.5:
            lines.append("HAVING count(*) %s %s" % (r.choice([">", ">=", "="]), self.value_int()))
        return "many", lines

    def returning(self, cols, lines):
        if self.r.random() < 0.5:
            return "exec"
        picked = self.r.sample(cols, self.r.randint(1, len(cols)))
        lines.append("RETURNING " + ", ".join(c for c, _, _ in picked))
        return self.r.choice(["one", "many"])

    def insert(self):
        r = self.r
        table = r.choice(list(SCHEMA))
        cols = SCHEMA[table]
        chosen = [c for c in cols if not (c[2] or c[3]) or r.random() < 0.6]
        r.shuffle(chosen)
        lines = ["INSERT INTO %s (%s)" % (table, ", ".join(c[0] for c in chosen)),
                 "VALUES (%s)" % ", ".join(self.value(c[1]) for c in chosen)]
        if r.random() < 0.25:
            lines.append("ON CONFLICT DO NOTHING")
        return self.returning([(c, k, n) for c, k, n, _ in cols], lines), lines

    def update(self):
        r = self.r
        table = r.choice(list(SCHEMA))
        cols = [(c, k, n) for c, k, n, _ in SCHEMA[table]]
        targets = r.sample(cols[1:], r.randint(1, len(cols) - 1))
        sets = ["%s = %s" % (c, "NULL" if n and r.random() < 0.2 else self.value(k)) for c, k, n in targets]
        lines = ["UPDATE %s" % table, "SET " + sets[0] + ("," if len(sets) > 1 else "")]
        lines += ["  " + s + ("," if i < len(sets) - 2 else "") for i, s in enumerate(sets[1:])]
        self.where(cols, lines)
        return self.returning(cols, lines), lines

    def delete(self):
        table = self.r.choice(list(SCHEMA))
        cols = [(c, k, n) for c, k, n, _ in SCHEMA[table]]
        lines = ["DELETE FROM %s" % table]
        self.where(cols, lines)
        return self.returning(cols, lines), lines

    def statement(self):
        self.params = 0
        pick = self.r.choices([self.select, self.aggregate, self.insert, self.update, self.delete],
                              weights=[35, 15, 20, 20, 10])[0]
        return pick()

    # -- mistakes -------------------------------------------------------
    def broken(self):
        """(mode, lines, index of the wrong line, what was done)."""
        r = self.r
        while True:
            mode, lines = self.statement()
            how = r.choice(["column", "table", "type", "count", "function", "paren", "keyword", "nocolumn_in_list"])
            out = self.apply(how, list(lines))
            if out is not None:
                return mode, out[0], out[1], how

    def apply(self, how, lines):
        r = self.r
        def pick(pattern):
            hits = [(i, m) for i, line in enumerate(lines) for m in re.finditer(pattern, line)]
            return r.choice(hits) if hits else None

        def cut(i, m, text, group=0):
            lines[i] = lines[i][:m.start(group)] + text + lines[i][m.end(group):]
            return lines, i

        names = "|".join(sorted({c for t in SCHEMA.values() for c, *_ in t}, key=len, reverse=True))
        outside = r"(?<![\w'])"
        if how == "column":
            hit = pick(outside + r"(?:[ab]\.)?\b(%s)\b(?![\w'])" % names)
            return hit and cut(*hit, "nope", 1)
        if how == "table":
            hit = pick(r"(?:FROM|INTO|UPDATE|JOIN) (\w+)")
            return hit and cut(*hit, "missing_table", 1)
        if how == "type":
            for c, lit in (("price|id|author_id|book_id|tag_id", "'abc'"), ("name|title|label", "12"),
                           ("active", "'yes'"), ("rating", "'high'")):
                hit = pick(r"\b(?:%s) (?:=|<>|<|>=) (\$\d+|-?\d+\b|TRUE|FALSE|'(?:[^']|'')*')" % c)
                if hit:
                    i, m = hit
                    if m[1].startswith("$"):
                        return None  # would also leave a gap in the parameter numbers
                    return cut(i, m, lit, 1)
            return None
        if how == "count":
            hit = pick(r"^VALUES \((.*)\)$")
            return hit and cut(*hit, hit[1][1] + ", 1", 1)
        if how == "function":
            hit = pick(r"\b(count|min|max|sum)\(")
            return hit and cut(*hit, "median_of", 1)
        if how == "paren":
            hit = pick(r"(?:IN|VALUES) \(.*(\))")
            return hit and cut(*hit, "", 1)
        if how == "keyword":
            hit = pick(r"^(WHERE|GROUP BY|ORDER BY|VALUES|SET|FROM)\b")
            return hit and cut(*hit, r.choice(["WERE", "GRUP", "FORM"]), 1)
        if how == "nocolumn_in_list":
            hit = pick(r"^(?:INSERT INTO \w+ \(|RETURNING )(\w+)")
            return hit and cut(*hit, "ghost", 1)
        return None
