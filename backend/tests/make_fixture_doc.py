"""生成一份测试用的课程讲义 DOCX，用于验证「上传 → 分块 → 向量化 → 检索 → 作答」。"""
from pathlib import Path

from docx import Document
from docx.shared import Pt

OUT = str(Path(__file__).parent / "fixtures" / "os-ch3-scheduling.docx")

SECTIONS = [
    (
        "3.1 进程调度的基本概念",
        [
            "进程调度（Process Scheduling）是操作系统内核的核心功能，负责从就绪队列中"
            "选择一个进程，把 CPU 分配给它执行。调度的目标是同时兼顾吞吐量与响应延迟。",
            "调度发生在四种情形下：进程从运行态转为等待态、从运行态转为就绪态、"
            "从等待态转为就绪态，以及进程终止。前两种属于非抢占式调度，后两种属于抢占式调度。",
            "需要区分三个时间概念：周转时间 = 完成时刻 - 到达时刻；"
            "带权周转时间 = 周转时间 / 服务时间；响应时间 = 首次获得 CPU 的时刻 - 到达时刻。",
        ],
    ),
    (
        "3.2 先来先服务 FCFS",
        [
            "FCFS（First Come First Served）按到达顺序调度，是非抢占式算法，实现最简单，"
            "只需一个 FIFO 队列。",
            "它的致命缺陷是护航效应（Convoy Effect）：一个 CPU 密集型的长进程排在前面时，"
            "后面所有短进程都要等它跑完，导致平均周转时间急剧恶化。",
            "举例：三个进程 P1、P2、P3 服务时间分别为 24、3、3，同时到达。"
            "FCFS 下平均周转时间为 (24 + 27 + 30) / 3 = 27；"
            "若按短作业优先，则为 (3 + 6 + 30) / 3 = 13。",
        ],
    ),
    (
        "3.3 短作业优先 SJF 与 SRTF",
        [
            "SJF（Shortest Job First）每次选择服务时间最短的进程，可以证明在非抢占式调度中"
            "它使平均周转时间最小。",
            "SRTF（Shortest Remaining Time First）是 SJF 的抢占式版本，"
            "新进程到达时若其剩余时间短于当前进程的剩余时间，则立即抢占。"
            "SRTF 进一步降低了平均周转时间，但代价是更多的上下文切换。",
            "SJF 的工程难点在于「服务时间无法预知」，实际系统只能靠历史数据做指数平均预测，"
            "常用公式为 τ(n+1) = α·t(n) + (1-α)·τ(n)，其中 α 通常取 0.5。",
        ],
    ),
    (
        "3.4 时间片轮转 RR",
        [
            "RR（Round Robin）按固定时间片轮流调度，是分时系统的标配。"
            "时间片 q 过大则退化为 FCFS，过小则上下文切换开销占比过高。",
            "经验上时间片应略大于一次典型的交互所需时间，通常在 10ms 到 100ms 之间。"
            "若上下文切换开销为 1ms，q = 10ms 时有效 CPU 利用率约为 90%。",
            "RR 保证响应时间上界：n 个进程、时间片 q 时，最坏响应时间约为 (n-1)·q。",
        ],
    ),
    (
        "3.5 优先级调度与多级反馈队列",
        [
            "优先级调度为每个进程分配优先级，每次选最高优先级者。"
            "低优先级进程可能长期得不到 CPU，这种现象称为饥饿（Starvation）。",
            "解决饥饿的标准手段是老化（Aging）：等待越久优先级越高，"
            "例如每隔 10 分钟把等待进程的优先级提升一级。",
            "多级反馈队列（MLFQ, Multi-Level Feedback Queue）用多个优先级队列近似 SJF："
            "新进程进入最高优先级队列，用完时间片仍未完成则降级；"
            "低优先级队列时间片更长。这样既照顾交互型短作业，又不饿死长作业。",
        ],
    ),
    (
        "3.6 上下文切换的开销",
        [
            "上下文切换（Context Switch）指保存当前进程的寄存器现场、"
            "恢复下一个进程的现场，涉及 PCB 读写与 TLB 失效。",
            "一次上下文切换的典型开销在 1 到 10 微秒量级，"
            "看似很小，但在高频调度下会显著吞噬 CPU 时间。",
            "优化手段包括：减少不必要的切换、使用更大时间片、"
            "以及通过 CPU 亲和性（Affinity）让进程尽量留在同一核心以减少缓存失效。",
        ],
    ),
    (
        "3.7 本章要点回顾",
        [
            "评价调度算法要看四个指标：CPU 利用率、吞吐量、周转时间、响应时间。"
            "批处理系统偏重吞吐量，分时系统偏重响应时间，实时系统偏重可预测性。",
            "没有万能算法：FCFS 简单但护航效应严重，SJF 理论最优但不可预知，"
            "RR 响应好但切换多，MLFQ 综合最优但参数难调。",
        ],
    ),
]


def build() -> None:
    doc = Document()
    style = doc.styles["Normal"]
    style.font.name = "DejaVu Sans"
    style.font.size = Pt(11)

    doc.add_heading("操作系统 第 3 章 进程调度", level=1)
    doc.add_paragraph(
        "本章介绍进程调度的基本概念、四类经典调度算法及其评价指标，"
        "并分析上下文切换的开销与优化方向。"
    )
    for title, paragraphs in SECTIONS:
        doc.add_heading(title, level=2)
        for text in paragraphs:
            doc.add_paragraph(text)
    doc.save(OUT)
    print(f"已生成 {OUT}")


if __name__ == "__main__":
    Path(OUT).parent.mkdir(parents=True, exist_ok=True)
    build()
