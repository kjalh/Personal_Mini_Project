"""compose 데이터셋 공유용 요약 카드(총합 1장 + 데이터셋별 6장)를 생성한다.

만드는 것 (data/reports/compose_cards/):
  00_compose_overview.png     compose 6종 총합 (02_class_ratio 스타일 + 비중/분할 요약)
  01_taco.png ~ 06_howa.png   각 데이터셋별 대표 샘플 3장(bbox 포함) + 클래스 비율

실행: data/ 에서  python scripts/make_compose_cards.py
"""
from __future__ import annotations

import random
from pathlib import Path

import matplotlib.gridspec as gridspec
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

from _common import (
    CLASSES,
    CLASS_KO,
    COLORS,
    DATA,
    DATASETS,
    REPORTS,
    SPLIT_KO,
    SPLITS,
    class_label,
    dataset_stats,
    setup_korean_font,
    total,
)

OUT = REPORTS / "compose_cards"
COMPOSE_KEYS = ["taco", "drinking_waste", "plastopol", "click", "tod", "howa"]
IMAGE_EXT = {".jpg", ".jpeg", ".png"}

DATASET_DESC = {
    "taco": "야외·실내 자연 배경의 다중 객체 쓰레기 (CC BY 4.0 / MIT)",
    "drinking_waste": "음료 용기(플라스틱·캔·유리) 특화 단일·근접 촬영 (CC0 1.0)",
    "plastopol": "실외 바닥 쓰레기 · 줍줍 4클래스 재라벨링 적용 (CC BY 4.0)",
    "click": "야외 지표면·거리 환경 일반/플라스틱 쓰레기 (MIT)",
    "tod": "고해상도(1280×720) 다중 쓰레기 밀집 장면 (Open)",
    "howa": "야외 로봇 파지 시점 · 4클래스 균형 구성 (비영리 연구용)",
}


def text_color(hex_color: str) -> str:
    r, g, b = (int(hex_color[i : i + 2], 16) for i in (1, 3, 5))
    return "black" if 0.299 * r + 0.587 * g + 0.114 * b > 160 else "white"


def read_yolo(label_path: Path) -> list[tuple[int, float, float, float, float]]:
    if not label_path.exists():
        return []
    boxes = []
    for line in label_path.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) == 5:
            boxes.append((int(parts[0]), float(parts[1]), float(parts[2]), float(parts[3]), float(parts[4])))
    return boxes


def load_pil_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in (
        "C:/Windows/Fonts/malgunbd.ttf",
        "C:/Windows/Fonts/malgun.ttf",
        "/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf",
    ):
        if Path(path).exists():
            return ImageFont.truetype(path, size=size)
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def pick_representative_samples(prefix: str, n: int = 3, seed: int = 42) -> list[tuple[str, Path, list]]:
    """클래스 다양성과 박스 시인성이 좋은 대표 샘플 n장을 결정론적으로 고른다."""
    rng = random.Random(seed)
    candidates: list[tuple[float, set[int], str, Path, list]] = []
    for split in ("val", "train"):
        img_dir = DATA / f"{prefix}_yolo" / "images" / split
        lbl_dir = DATA / f"{prefix}_yolo" / "labels" / split
        if not img_dir.exists():
            continue
        paths = sorted(p for p in img_dir.iterdir() if p.suffix.lower() in IMAGE_EXT)
        # 너무 많은 폴더는 균일 샘플링으로 빠르게 후보 확보
        if len(paths) > 350:
            paths = rng.sample(paths, 350)
        for p in paths:
            boxes = read_yolo(lbl_dir / f"{p.stem}.txt")
            if not (1 <= len(boxes) <= 6):
                continue
            areas = [bw * bh for _, _, _, bw, bh in boxes]
            # 너무 작거나 화면 전체를 덮는 박스 제외
            if min(areas) < 0.015 or max(areas) > 0.72:
                continue
            cls_set = {c for c, *_ in boxes if 0 <= c < len(CLASSES)}
            if not cls_set:
                continue
            # 점수: 클래스 다양성 + 적당한 박스 크기(0.05~0.35) + 박스 1~3개 선호
            mid_score = sum(1.0 for a in areas if 0.04 <= a <= 0.35) / len(areas)
            count_score = 1.0 if 1 <= len(boxes) <= 3 else 0.6
            score = len(cls_set) * 2.0 + mid_score + count_score + rng.random() * 0.25
            candidates.append((score, cls_set, split, p, boxes))

    candidates.sort(key=lambda item: item[0], reverse=True)
    picked: list[tuple[str, Path, list]] = []
    covered: set[int] = set()

    # 1차: 새로운 클래스를 커버하는 후보 우선 선택
    for _, cls_set, split, p, boxes in candidates:
        if len(picked) >= n:
            break
        if cls_set - covered:
            picked.append((split, p, boxes))
            covered |= cls_set

    # 2차: 부족하면 점수 상위에서 채움
    used = {p for _, p, _ in picked}
    for _, _, split, p, boxes in candidates:
        if len(picked) >= n:
            break
        if p not in used:
            picked.append((split, p, boxes))
            used.add(p)

    return picked


def render_annotated_sample(image_path: Path, boxes: list, box_w: int = 640, box_h: int = 440) -> np.ndarray:
    """EXIF 회전을 반영해 이미지를 로드하고, 4:3 느낌의 깔끔한 프레임에 bbox를 그려 반환한다."""
    img = ImageOps.exif_transpose(Image.open(image_path)).convert("RGB")
    iw, ih = img.size
    # 비율 유지하며 캔버스 안에 맞춤 (여백은 연한 회색)
    scale = min(box_w / iw, box_h / ih)
    nw, nh = max(1, int(round(iw * scale))), max(1, int(round(ih * scale)))
    img = img.resize((nw, nh), Image.Resampling.LANCZOS)

    draw = ImageDraw.Draw(img)
    font = load_pil_font(17)
    line_w = max(3, nw // 170)

    for c, cx, cy, bw, bh in boxes:
        if not (0 <= c < len(CLASSES)):
            continue
        x0 = max(0, int((cx - bw / 2) * nw))
        y0 = max(0, int((cy - bh / 2) * nh))
        x1 = min(nw - 1, int((cx + bw / 2) * nw))
        y1 = min(nh - 1, int((cy + bh / 2) * nh))
        color = COLORS[c]
        label = f"{CLASS_KO[CLASSES[c]]}"
        draw.rectangle([x0, y0, x1, y1], outline=color, width=line_w)

        tb = draw.textbbox((0, 0), label, font=font)
        tw, th = tb[2] - tb[0], tb[3] - tb[1]
        pad_x, pad_y = 6, 3
        ty0 = y0 - th - pad_y * 2 if y0 >= th + pad_y * 2 + 2 else y0
        draw.rectangle([x0, ty0, x0 + tw + pad_x * 2, ty0 + th + pad_y * 2], fill=color)
        draw.text((x0 + pad_x, ty0 + pad_y - 1), label, fill=text_color(color), font=font)

    canvas = Image.new("RGB", (box_w, box_h), "#f4f6f9")
    canvas.paste(img, ((box_w - nw) // 2, (box_h - nh) // 2))
    return np.asarray(canvas)


def draw_stacked_ratio(ax, rows_data, *, show_legend: bool = True, bar_height: float = 0.68, font_size: int = 9):
    """02_class_ratio.png 스타일의 100% 누적 가로 막대그래프."""
    labels = [r[0] for r in rows_data]
    ys = list(range(len(rows_data))[::-1])
    left = [0.0] * len(rows_data)

    for k, (cls_name, color) in enumerate(zip(CLASSES, COLORS)):
        widths = []
        for _, values in rows_data:
            s = sum(values)
            widths.append(values[k] / s * 100.0 if s else 0.0)
        ax.barh(
            ys,
            widths,
            height=bar_height,
            left=left,
            color=color,
            label=class_label(cls_name),
            edgecolor="white",
            linewidth=0.8,
        )
        for y, l, w in zip(ys, left, widths):
            if w >= 5.5:
                ax.text(
                    l + w / 2,
                    y,
                    f"{w:.0f}%",
                    ha="center",
                    va="center",
                    fontsize=font_size,
                    fontweight="bold",
                    color=text_color(color),
                )
        left = [l + w for l, w in zip(left, widths)]

    ax.set_yticks(ys, labels, fontsize=10)
    ax.set_xlim(0, 100)
    ax.set_xlabel("박스 비율 (%)", fontsize=10)
    ax.spines[["top", "right"]].set_visible(False)
    if show_legend:
        ax.legend(
            loc="upper center",
            bbox_to_anchor=(0.5, -0.18),
            ncol=len(CLASSES),
            frameon=False,
            fontsize=10,
        )


def make_overview_card(stats: dict, names: dict) -> Path:
    """00_compose_overview.png: compose 6종 총합 페이지."""
    fig = plt.figure(figsize=(13.5, 9.8), facecolor="white")
    gs = gridspec.GridSpec(
        3,
        2,
        height_ratios=[0.48, 2.35, 1.55],
        width_ratios=[1.15, 1.0],
        hspace=0.72,
        wspace=0.28,
        left=0.16,
        right=0.95,
        top=0.94,
        bottom=0.10,
    )

    total_imgs = sum(total(stats[p], "images") for p in COMPOSE_KEYS)
    total_boxes = sum(total(stats[p], "boxes") for p in COMPOSE_KEYS)
    split_imgs = {sp: sum(stats[p][sp]["images"] for p in COMPOSE_KEYS if sp in stats[p]) for sp in SPLITS}
    compose_cls = [sum(total(stats[p], "class_boxes")[c] for p in COMPOSE_KEYS) for c in range(len(CLASSES))]

    # ── 상단 헤더 ───────────────────────────────────────────────────────────────
    ax_head = fig.add_subplot(gs[0, :])
    ax_head.axis("off")
    ax_head.text(
        0.0,
        0.78,
        "JubJub Compose 데이터셋 총합 구성 (6종 통합)",
        fontsize=17,
        fontweight="bold",
        color="#111827",
        va="top",
    )
    ax_head.text(
        0.0,
        0.22,
        f"전체 이미지 {total_imgs:,}장 (학습 {split_imgs['train']:,} · 검증 {split_imgs['val']:,} · 시험 {split_imgs['test']:,})   |   "
        f"전체 박스 {total_boxes:,}개 (평균 {total_boxes / total_imgs:.2f}개/장)   |   4클래스 통일 스키마",
        fontsize=10.5,
        color="#4b5563",
        va="top",
    )

    # ── 중단: 02_class_ratio.png 동일 스타일 클래스 비율 그래프 ─────────────────
    ax_ratio = fig.add_subplot(gs[1, :])
    rows = []
    img_notes = []
    for p in COMPOSE_KEYS:
        cb = total(stats[p], "class_boxes")
        im = total(stats[p], "images")
        rows.append((f"{names[p]} ({sum(cb):,})", cb))
        img_notes.append(f"{im:,}장 ({im / total_imgs * 100:.1f}%)")
    rows.append((f"Compose 합계 ({sum(compose_cls):,})", compose_cls))
    img_notes.append(f"{total_imgs:,}장 (100%)")

    draw_stacked_ratio(ax_ratio, rows, show_legend=True, bar_height=0.66, font_size=9)
    ax_ratio.set_title("데이터셋별 클래스 비율 (괄호는 박스 수 · 우측은 이미지 수 및 비중)", fontsize=12, fontweight="bold", pad=10)
    # 합계 행 강조선 & 굵은 라벨
    ax_ratio.axhline(0.5, color="#9ca3af", linestyle="--", linewidth=0.9)
    ax_ratio.get_yticklabels()[-1].set_fontweight("bold")
    ax_ratio.get_yticklabels()[-1].set_color("#111827")
    ax_ratio.set_xlim(0, 118)
    ax_ratio.set_xticks([0, 20, 40, 60, 80, 100])
    for y, note in zip(range(len(rows))[::-1], img_notes):
        ax_ratio.text(
            101.5,
            y,
            note,
            ha="left",
            va="center",
            fontsize=9,
            fontweight="bold" if y == 0 else "normal",
            color="#111827" if y == 0 else "#4b5563",
        )

    # ── 하단 좌: 데이터셋별 분할 이미지 수 (학습/검증/시험) ─────────────────────
    ax_img = fig.add_subplot(gs[2, 0])
    ys = list(range(len(COMPOSE_KEYS))[::-1])
    split_colors = {"train": "#3b82f6", "val": "#93c5fd", "test": "#cbd5e1"}
    left = [0] * len(COMPOSE_KEYS)
    for sp in SPLITS:
        vals = [stats[p].get(sp, {}).get("images", 0) for p in COMPOSE_KEYS]
        ax_img.barh(ys, vals, left=left, height=0.62, color=split_colors[sp], label=SPLIT_KO[sp], edgecolor="white", linewidth=0.6)
        left = [l + v for l, v in zip(left, vals)]
    max_img = max(left)
    for y, tot in zip(ys, left):
        ax_img.text(tot + max_img * 0.02, y, f"{tot:,}장", va="center", ha="left", fontsize=8.5, color="#374151")
    ax_img.set_yticks(ys, [names[p] for p in COMPOSE_KEYS], fontsize=9.5)
    ax_img.set_xlim(0, max_img * 1.24)
    ax_img.set_xlabel("이미지 수 (장)", fontsize=9.5)
    ax_img.set_title("데이터셋별 이미지 수 (학습 / 검증 / 시험)", fontsize=11, fontweight="bold", pad=8)
    ax_img.legend(loc="upper right", frameon=True, facecolor="white", edgecolor="#e5e7eb", fontsize=8.5)
    ax_img.spines[["top", "right"]].set_visible(False)

    # ── 하단 우: Compose 합계 분할별 클래스 박스 수 ─────────────────────────────
    ax_sp = fig.add_subplot(gs[2, 1])
    width = 0.2
    for c, (cls_name, color) in enumerate(zip(CLASSES, COLORS)):
        vals = [sum(stats[p][sp]["class_boxes"][c] for p in COMPOSE_KEYS if sp in stats[p]) for sp in SPLITS]
        xs = [i + (c - 1.5) * width for i in range(len(SPLITS))]
        bars = ax_sp.bar(xs, vals, width, color=color, label=CLASS_KO[cls_name])
        ax_sp.bar_label(bars, labels=[f"{v:,}" for v in vals], padding=2, fontsize=7, rotation=90)
    top_val = max(
        sum(stats[p][sp]["class_boxes"][c] for p in COMPOSE_KEYS if sp in stats[p])
        for sp in SPLITS
        for c in range(len(CLASSES))
    )
    ax_sp.set_ylim(0, top_val * 1.32)
    ax_sp.set_xticks(range(len(SPLITS)), [f"{SPLIT_KO[sp]}\n({split_imgs[sp]:,}장)" for sp in SPLITS], fontsize=9.5)
    ax_sp.set_ylabel("박스 수", fontsize=9.5)
    ax_sp.set_title("Compose 분할별 클래스 박스 수", fontsize=11, fontweight="bold", pad=8)
    ax_sp.spines[["top", "right"]].set_visible(False)

    fig.text(
        0.16,
        0.015,
        "※ AIHub 생활폐기물(115,055장)은 사전학습(train_aihub.txt) 전용으로 별도 분리되어 Compose 기본 합계에는 포함되지 않습니다.",
        fontsize=8.5,
        color="#6b7280",
    )

    out_path = OUT / "00_compose_overview.png"
    fig.savefig(out_path, dpi=180, facecolor="white")
    plt.close(fig)
    return out_path


def make_dataset_card(index: int, prefix: str, stats: dict, names: dict, compose_total_imgs: int, compose_total_boxes: int) -> Path:
    """개별 데이터셋 공유 카드: 대표 샘플 3장 + 클래스 비율 + 핵심 수치."""
    s = stats[prefix]
    imgs = total(s, "images")
    boxes = total(s, "boxes")
    cb = total(s, "class_boxes")
    sp_str = " / ".join(f"{SPLIT_KO[sp]} {s[sp]['images']:,}" for sp in SPLITS if sp in s)

    samples = pick_representative_samples(prefix, n=3, seed=42 + index)

    fig = plt.figure(figsize=(13.5, 7.2), facecolor="white")
    gs = gridspec.GridSpec(
        3,
        3,
        height_ratios=[0.65, 2.55, 1.05],
        hspace=0.28,
        wspace=0.08,
        left=0.05,
        right=0.95,
        top=0.93,
        bottom=0.11,
    )

    # ── 상단 헤더 ───────────────────────────────────────────────────────────────
    ax_head = fig.add_subplot(gs[0, :])
    ax_head.axis("off")
    ax_head.set_xlim(0, 1)
    ax_head.set_ylim(0, 1)
    ax_head.text(0.0, 0.88, f"{index:02d}. {names[prefix]}", fontsize=18, fontweight="bold", color="#111827", va="top")
    ax_head.text(0.0, 0.34, DATASET_DESC.get(prefix, ""), fontsize=10.5, color="#4b5563", va="top")

    # 우측 핵심 통계 카드 3개
    kpis = [
        ("이미지 수", f"{imgs:,}장", f"{sp_str}"),
        ("총 박스 수", f"{boxes:,}개", f"장당 평균 {boxes / imgs:.2f}개"),
        ("Compose 비중", f"{imgs / compose_total_imgs * 100:.1f}%", f"박스 기준 {boxes / compose_total_boxes * 100:.1f}%"),
    ]
    for i, (k_label, k_val, k_sub) in enumerate(kpis):
        x0 = 0.49 + i * 0.175
        rect = FancyBboxPatch(
            (x0, 0.10),
            0.158,
            0.80,
            boxstyle="round,pad=0.008,rounding_size=0.025",
            facecolor="#f8fafc",
            edgecolor="#e2e8f0",
            linewidth=1.0,
        )
        ax_head.add_patch(rect)
        ax_head.text(x0 + 0.012, 0.80, k_label, fontsize=8.5, color="#64748b", va="top")
        ax_head.text(x0 + 0.012, 0.56, k_val, fontsize=13.5, fontweight="bold", color="#0f172a", va="top")
        ax_head.text(x0 + 0.012, 0.25, k_sub, fontsize=7.5, color="#475569", va="top")

    # ── 중단: 대표 샘플 이미지 3장 (bbox 오버레이) ─────────────────────────────
    for col in range(3):
        ax = fig.add_subplot(gs[1, col])
        if col < len(samples):
            sp, img_path, img_boxes = samples[col]
            arr = render_annotated_sample(img_path, img_boxes)
            ax.imshow(arr)
            cls_summary = ", ".join(
                f"{CLASS_KO[CLASSES[c]]}×{sum(1 for b in img_boxes if b[0] == c)}"
                for c in sorted({b[0] for b in img_boxes if 0 <= b[0] < len(CLASSES)})
            )
            ax.set_title(f"샘플 {col + 1}  [{SPLIT_KO[sp]}]  {cls_summary}", fontsize=9.5, color="#374151", pad=6)
        ax.set_xticks([])
        ax.set_yticks([])
        for spine in ax.spines.values():
            spine.set_edgecolor("#e2e8f0")
            spine.set_linewidth(1.0)

    # ── 하단: 클래스 비율 100% 가로 막대 + 상세 수치 ───────────────────────────
    ax_bar = fig.add_subplot(gs[2, :])
    draw_stacked_ratio(
        ax_bar,
        [("", cb)],
        show_legend=False,
        bar_height=0.52,
        font_size=10.5,
    )
    ax_bar.set_yticks([])
    ax_bar.spines["left"].set_visible(False)
    ax_bar.set_ylim(-0.55, 0.55)
    ax_bar.set_xlabel("")
    ax_bar.set_title(f"클래스별 박스 비율 및 개수 (총 {boxes:,}개)", fontsize=11, fontweight="bold", loc="left", pad=8)

    # 범례 자리에 각 클래스의 정확한 박스 수와 비율 표시
    handles, _ = ax_bar.get_legend_handles_labels()
    detailed_labels = [
        f"{CLASS_KO[c]} ({c}): {cb[i]:,}개 ({cb[i] / boxes * 100:.1f}%)" if boxes else f"{CLASS_KO[c]}: 0"
        for i, c in enumerate(CLASSES)
    ]
    ax_bar.legend(
        handles,
        detailed_labels,
        loc="upper center",
        bbox_to_anchor=(0.5, -0.34),
        ncol=4,
        frameon=False,
        fontsize=9.5,
        columnspacing=1.6,
    )

    out_path = OUT / f"{index:02d}_{prefix}.png"
    fig.savefig(out_path, dpi=180, facecolor="white")
    plt.close(fig)
    return out_path


def main() -> None:
    setup_korean_font()
    OUT.mkdir(parents=True, exist_ok=True)
    names = dict(DATASETS)
    stats = {p: dataset_stats(p) for p in COMPOSE_KEYS}
    total_imgs = sum(total(stats[p], "images") for p in COMPOSE_KEYS)
    total_boxes = sum(total(stats[p], "boxes") for p in COMPOSE_KEYS)

    overview = make_overview_card(stats, names)
    print(f"저장: {overview}")
    for idx, prefix in enumerate(COMPOSE_KEYS, start=1):
        path = make_dataset_card(idx, prefix, stats, names, total_imgs, total_boxes)
        print(f"저장: {path}")


if __name__ == "__main__":
    main()
