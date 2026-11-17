"""生成走查用的 docx：一份「数据库系统原理 · 第 10 章事务与并发控制」复习提纲。

刻意放进去几个只可能来自这份文件的具体数字（实验三评分、扣分规则、实验环境），
用来检验回答是不是真的读了文件，而不是泛泛而谈。
"""
from docx import Document
from docx.shared import Pt

doc = Document()
doc.add_heading("数据库系统原理 · 第 10 章 事务与并发控制 复习提纲", level=1)

doc.add_paragraph("课程：数据库系统原理（2026 秋）　授课教师：王老师　教材：Silberschatz《数据库系统概念》")

doc.add_heading("一、事务的 ACID 性质", level=2)
doc.add_paragraph(
    "事务是数据库中不可分割的逻辑工作单元。ACID 分别指原子性（Atomicity）、一致性（Consistency）、"
    "隔离性（Isolation）、持久性（Durability）。"
)
doc.add_paragraph("原子性由 undo 日志保证，持久性由 redo 日志（WAL）保证，隔离性由并发控制协议保证。")

doc.add_heading("二、并发异常与隔离级别", level=2)
doc.add_paragraph("本课程把并发异常归纳为三类：脏读、不可重复读、幻读。")
doc.add_paragraph(
    "SQL 标准定义四个隔离级别：READ UNCOMMITTED、READ COMMITTED、REPEATABLE READ、SERIALIZABLE。"
    "级别越高并发度越低。"
)
doc.add_paragraph(
    "课程约定：本学期实验环境统一使用 MySQL 8.0，其默认隔离级别是 REPEATABLE READ；"
    "实验里要求手动 SET SESSION TRANSACTION ISOLATION LEVEL 逐个验证三类异常。"
)

doc.add_heading("三、两阶段锁（2PL）", level=2)
doc.add_paragraph(
    "2PL 要求每个事务分扩展阶段和收缩阶段：扩展阶段只能加锁，收缩阶段只能释放锁。"
    "严格 2PL 要求所有锁在事务提交时才释放，可以避免级联回滚。"
)
doc.add_paragraph("死锁检测采用等待图（wait-for graph），环出现即判定死锁，通常选择回滚代价最小的事务。")

doc.add_heading("四、考核与实验安排（本课程特有）", level=2)
doc.add_paragraph("实验三：并发控制与隔离级别验证，占总评 15%。评分构成如下：")
doc.add_paragraph("1）实验报告 40 分，要求贴出两个会话的完整 SQL 与结果截图；", style="List Bullet")
doc.add_paragraph("2）现场演示 60 分，随机抽一个隔离级别让你当场复现对应异常；", style="List Bullet")
doc.add_paragraph("3）迟交每天扣 5 分，最多扣 20 分；逾期超过 4 天按 0 分计。", style="List Bullet")
doc.add_paragraph("提交截止：第 12 周周五 23:59，提交到教学网，文件名格式为 学号_姓名_实验三.pdf。")

doc.add_heading("五、练习题", level=2)
doc.add_paragraph("1. 说明 REAPEATABLE READ 相比 READ COMMITTED 如何避免不可重复读。")
doc.add_paragraph("2. 举一个 2PL 下仍可能发生幻读的例子，并说明如何用间隙锁解决。")
doc.add_paragraph("3. 判断：严格 2PL 一定不会死锁。（　）")

for p in doc.paragraphs:
    for r in p.runs:
        if p.style.name.startswith("Heading"):
            r.font.size = Pt(14)

out = r"E:\code\final-speedrun\frontend\shots\review-user\_data\数据库事务复习提纲.docx"
doc.save(out)
print("saved:", out)
