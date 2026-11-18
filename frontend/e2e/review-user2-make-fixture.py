# -*- coding: utf-8 -*-
"""生成一份像样的课程复习材料 DOCX：数据库系统原理 期末复习提纲（第 1-5 章）。"""
from docx import Document
from docx.shared import Pt, Cm, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH

OUT = r"E:\code\final-speedrun\frontend\e2e\review-user2-数据库系统原理-期末复习提纲.docx"

doc = Document()
style = doc.styles["Normal"]
style.font.name = "宋体"
style.font.size = Pt(10.5)

def h(text, level=1):
    p = doc.add_heading(text, level=level)
    return p

def para(text):
    p = doc.add_paragraph(text)
    p.paragraph_format.space_after = Pt(4)
    return p

def bullet(text):
    return doc.add_paragraph(text, style="List Bullet")

def code(text):
    p = doc.add_paragraph()
    r = p.add_run(text)
    r.font.name = "Consolas"
    r.font.size = Pt(9)
    r.font.color.rgb = RGBColor(0x33, 0x33, 0x33)
    return p

doc.add_heading("数据库系统原理 · 期末复习提纲", 0)
para("适用课程：2026 秋季《数据库系统原理》，教材 Silberschatz《数据库系统概念》。整理人：刘泊鑫。整理时间：2026-11-17。")
para("说明：本提纲按老师最后一节课划的范围整理，带 ★ 的是老师明确说「一定考」的。")

h("〇、考试范围与题型（老师最后一节课口径）", 1)
para("考试范围：第 1 章到第 5 章，第 6 章恢复系统不在考试范围，第 7 章只考函数依赖与范式（课件 §7 上半部分）。")
bullet("题型：判断题 10 分、选择题 20 分、SQL 手写 30 分、关系代数 10 分、范式与函数依赖 15 分、事务与并发 15 分。")
bullet("总分 100，平时分占 30%，期末占 70%。期末卷面 60 分及格线（卷面 60 分对应总评 72 分）。")
bullet("老师原话：SQL 手写题「不会给你提示，写不出来就是写不出来」，所以 SQL 一定要能背下来。")

h("一、关系模型与关系代数", 1)
para("关系（relation）= 表；元组（tuple）= 行；属性（attribute）= 列；域（domain）= 属性的取值范围。")
para("键：超键（superkey）、候选键（candidate key）、主键（primary key）、外键（foreign key）。一个关系可以有多个候选键，主键从中选一个。")
para("关系代数基本运算 6 个：选择 σ、投影 π、并 ∪、差 −、笛卡尔积 ×、更名 ρ。交 ∩、连接 ⋈、除 ÷ 都可以由基本运算导出。")
para("★ 除法运算：R(A,B) ÷ S(B) 得到 A 中那些「与 S 中所有 B 值都配对的」值。课件例题：student(sno, cno) ÷ course(cno) 得到选修了全部课程的学生学号。写不出除法时用「不存在-不存在」双重否定翻译成 SQL。")
para("★ 自然连接与等值连接的区别：自然连接自动去掉重复属性列，等值连接保留两边所有列。")
para("外连接：左外连接保留左表所有元组，右外连接保留右表，全外连接都保留。")

h("二、SQL（占 30 分，重中之重）", 1)
para("课件统一使用标准 SQL，示例库为 instructor / department / course / prereq / teaches / student / takes。")
para("instructor(ID, name, dept_name, salary)；department(dept_name, building, budget)；course(course_id, title, dept_name, credits)。")
h("2.1 基础查询", 2)
code("SELECT name, salary\nFROM instructor\nWHERE dept_name = 'Comp. Sci.' AND salary > 80000;")
para("★ 易错点：NULL 的比较。NULL 与任何值比较结果是 UNKNOWN，WHERE 只保留结果为 TRUE 的元组。所以 `WHERE salary > 80000` 会自动排除 salary 为 NULL 的行，不需要也不能写 `salary <> NULL`，必须写 `IS NULL`。")
para("★ 聚合与 NULL：COUNT(*) 统计行数包含 NULL；COUNT(salary) 不统计 NULL；SUM/AVG 忽略 NULL。")
para("★ GROUP BY 之后 SELECT 里只能出现分组属性和聚合函数，否则结果未定义。HAVING 是对分组做筛选，WHERE 是对元组做筛选，执行顺序是 FROM → WHERE → GROUP BY → HAVING → SELECT → ORDER BY。")
code("SELECT dept_name, AVG(salary) AS avg_salary\nFROM instructor\nGROUP BY dept_name\nHAVING AVG(salary) > 42000;")
para("★ 嵌套查询：IN / NOT IN / EXISTS / NOT EXISTS / SOME / ALL。NOT IN 遇到子查询结果含 NULL 会整体判为 UNKNOWN，这是最经典的坑；NOT EXISTS 没有这个问题，所以「选修了全部课程的学生」标准写法用 NOT EXISTS 两层嵌套，不要用 NOT IN。")
h("2.2 连接与视图", 2)
para("★ 外连接写法：`FROM instructor LEFT OUTER JOIN department USING (dept_name)`。USING 与 ON 的区别：USING 要求两边同名列，结果只保留一列。")
para("视图（view）是虚表，不存数据（物化视图除外）。视图可用于权限控制。可更新视图的条件：视图定义中只含一个表、不含聚合/分组/DISTINCT，否则不可更新。")
para("★ 完整性约束：实体完整性（主键非空且唯一）、参照完整性（外键要么为空、要么引用存在的主键）、用户定义完整性（CHECK、NOT NULL）。外键违约时默认拒绝（RESTRICT），也可以 ON DELETE CASCADE。")
h("2.3 手写 SQL 高频题", 2)
bullet("查每门课的平均分并按平均分降序，只显示平均分大于 80 的课程。")
bullet("查没有选修任何课程的学生姓名（NOT EXISTS 或 LEFT JOIN ... IS NULL）。")
bullet("查工资高于本系平均工资的教师（相关子查询）。")
bullet("把 Comp. Sci. 系所有教师工资上调 10%。")
bullet("创建带外键与 CHECK 的表，并写出一条会触发违约的插入语句。")

h("三、函数依赖与范式（15 分）", 1)
para("★ 函数依赖 X → Y：同一 X 值不可能对应两个不同 Y 值。平凡函数依赖、完全函数依赖、部分函数依赖、传递函数依赖。")
para("★ 候选键求法：在函数依赖集 F 上求属性闭包 X+，若 X+ 包含全部属性且 X 极小，则 X 是候选键。做题先找「从不出现在右部」的属性，它一定在候选键里。")
para("★ 1NF：属性不可再分。2NF：1NF 且非主属性完全依赖于候选键（消除部分依赖）。3NF：2NF 且非主属性不传递依赖于候选键。BCNF：每个非平凡函数依赖 X → Y 的 X 都是超键。")
para("★ 3NF 与 BCNF 的取舍：BCNF 分解可能丢失函数依赖，3NF 分解一定保持函数依赖且无损连接（3NF 合成算法）。考试问「为什么实际工程常用 3NF」就答：BCNF 可能丢依赖，需要额外检查。")
para("★ 判断无损连接：分解 R 为 R1、R2，若 R1 ∩ R2 → R1 或 R1 ∩ R2 → R2 成立则无损。多表分解用表格法（chase）。")
para("例题：R(A,B,C,D)，F = {A→B, B→C, A→D}。候选键是 A；A→B→C 是传递依赖，所以 R 不是 3NF。分解为 R1(A,B,D)、R2(B,C) 后是 3NF 且无损（交集 B，B→C 成立）。")

h("四、事务与并发控制（15 分）", 1)
para("★ ACID：原子性 Atomicity、一致性 Consistency、隔离性 Isolation、持久性 Durability。原子性靠 undo 日志，持久性靠 redo 日志，隔离性靠并发控制协议，一致性由前三个共同保证。")
para("★ 事务状态：活动 → 部分提交 → 提交 / 失败 → 中止。中止后可以回滚（rollback）或重启。")
para("★ 调度与可串行化：冲突操作指不同事务对同一数据项、至少一个是写。冲突可串行化 ⇔ 优先图（precedence graph）无环。优先图：Ti 读 X 后 Tj 写 X，画 Ti → Tj。")
para("★ 两段锁协议（2PL）：增长阶段只能加锁不能解锁，收缩阶段只能解锁不能加锁。2PL 保证冲突可串行化，但**不能避免死锁**。严格 2PL（Strict 2PL）要求事务持有的排他锁直到提交后才释放，能保证可恢复性并避免级联回滚。")
para("★ 锁的类型：共享锁 S（读）、排他锁 X（写）。相容矩阵：S-S 相容，S-X 与 X-X 不相容。")
para("★ 死锁处理两种思路：预防（一次封锁法、顺序封锁法、wait-die / wound-wait 时间戳法）与检测（等待图，有环即死锁，选代价最小的事务回滚）。")
para("★ 隔离级别：READ UNCOMMITTED（脏读）、READ COMMITTED（不可重复读）、REPEATABLE READ（幻读）、SERIALIZABLE。MySQL InnoDB 默认 REPEATABLE READ，并用间隙锁在一定程度上避免幻读；标准 SQL 只要求 SERIALIZABLE 完全避免幻读。")

h("五、ER 模型与数据库设计", 1)
para("★ ER 图要素：实体（矩形）、属性（椭圆）、联系（菱形）、主键（下划线）。联系基数：1:1、1:N、M:N。M:N 联系必须单独建表。")
para("★ 弱实体：没有自己的主键，依赖强实体存在，用双线矩形表示，联系用双线菱形。")
para("★ ER 转关系模式：1:1 可把任一方主键放另一方；1:N 把 1 方主键放 N 方；M:N 单独建表，主键是两个外键的组合。")
para("★ 设计题常见失分：忘记给联系表加联合主键、把多值属性直接塞进一张表、把派生属性（如年龄）存进库。")

h("六、复习计划（我自己的安排，不是老师要求）", 1)
para("11-18：过一遍第 1、2 章 + 关系代数课后题 1-12。")
para("11-19：SQL 手写 20 题，重点 NOT EXISTS 与 GROUP BY/HAVING。")
para("11-20：函数依赖与范式，把课件 §7 的 8 道例题重做一遍。")
para("11-21：事务与并发，2PL 与可串行化判断各做 5 题；晚上做一套往年卷。")
para("11-22：错题回顾，只看看错的知识点，不再做新题。")

para("附：老师答疑时间 每周三 14:00-16:00，教三 512。考试地点待定，会发在群里。")

doc.save(OUT)
print("saved", OUT)
