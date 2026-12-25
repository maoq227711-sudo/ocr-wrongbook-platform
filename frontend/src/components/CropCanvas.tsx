/** 基于 Konva.js 的试卷交互式切题画布：支持“全页自动按题切分”、手动拖拽画框、题号标签展示与单题快捷移除 */

import React, { useEffect, useRef, useState } from "react";
import { Stage, Layer, Image as KonvaImage, Rect, Text, Group, Transformer } from "react-konva";
import type Konva from "konva";
import { Button, Space, Tag, Tooltip, message } from "antd";
import { DeleteOutlined, ClearOutlined, ExpandOutlined, ScissorOutlined } from "@ant-design/icons";
import type { CropBox } from "../types";

const MAX_CROP_BOXES = 20;

interface CropCanvasProps {
  imageUrl: string;
  boxes: CropBox[];
  onChange: (nextBoxes: CropBox[]) => void;
  onAutoSegment?: () => void;
  segmenting?: boolean;
}

const BOX_COLORS = ["#2563eb", "#059669", "#d97706", "#7c3aed", "#dc2626", "#0891b2"];

export const CropCanvas: React.FC<CropCanvasProps> = ({
  imageUrl,
  boxes,
  onChange,
  onAutoSegment,
  segmenting = false,
}) => {
  const wrapperRef = useRef<HTMLDivElement | null>(null);
  const trRef = useRef<Konva.Transformer | null>(null);
  const rectRefs = useRef<Record<string, Konva.Rect | null>>({});

  const [imgObj, setImgObj] = useState<HTMLImageElement | null>(null);
  const [stageSize, setStageSize] = useState({ width: 760, height: 520 });
  const [selectedId, setSelectedId] = useState<string | null>(null);

  // 正在拖拽新建的临时框（画布像素坐标）
  const [draftBox, setDraftBox] = useState<{ x: number; y: number; w: number; h: number } | null>(null);
  const drawStartRef = useRef<{ x: number; y: number } | null>(null);

  // 切图重置选框并按容器宽度自适应画布尺寸（支持侧边栏折叠响应）
  useEffect(() => {
    let active = true;
    setSelectedId(null);
    setDraftBox(null);
    drawStartRef.current = null;

    const recalcSize = (img: HTMLImageElement) => {
      const containerWidth = wrapperRef.current?.clientWidth || 760;
      const targetW = Math.min(Math.max(containerWidth - 16, 420), 920);
      const scale = targetW / Math.max(img.naturalWidth, 1);
      const targetH = Math.max(240, Math.round(img.naturalHeight * scale));
      setStageSize({ width: targetW, height: targetH });
    };

    const img = new window.Image();
    img.crossOrigin = "anonymous";
    let observer: ResizeObserver | null = null;
    img.onload = () => {
      if (!active) return;
      setImgObj(img);
      recalcSize(img);
      if (wrapperRef.current) {
        observer = new ResizeObserver(() => recalcSize(img));
        observer.observe(wrapperRef.current);
      }
    };
    img.src = imageUrl;
    return () => {
      active = false;
      observer?.disconnect();
    };
  }, [imageUrl]);

  // 防止拖拽画框时鼠标移出画布松开导致临时框卡死
  useEffect(() => {
    const handleWindowMouseUp = () => {
      if (drawStartRef.current) {
        drawStartRef.current = null;
        setDraftBox(null);
      }
    };
    window.addEventListener("mouseup", handleWindowMouseUp);
    return () => window.removeEventListener("mouseup", handleWindowMouseUp);
  }, []);

  // 同步 Transformer 到当前选中的矩形框
  useEffect(() => {
    const tr = trRef.current;
    if (!tr) return;
    if (selectedId && rectRefs.current[selectedId]) {
      tr.nodes([rectRefs.current[selectedId]!]);
      tr.getLayer()?.batchDraw();
    } else {
      tr.nodes([]);
      tr.getLayer()?.batchDraw();
    }
  }, [selectedId, boxes]);

  const clamp01 = (v: number) => Math.max(0, Math.min(1, Number(v.toFixed(4))));

  const handleMouseDown = (e: Konva.KonvaEventObject<MouseEvent>) => {
    const stage = e.target.getStage();
    if (!stage) return;

    const clickedOnEmpty = e.target === stage || e.target.name() === "paper-bg-image";
    if (!clickedOnEmpty) return;

    setSelectedId(null);
    const pos = stage.getPointerPosition();
    if (!pos) return;
    drawStartRef.current = { x: pos.x, y: pos.y };
    setDraftBox({ x: pos.x, y: pos.y, w: 0, h: 0 });
  };

  const handleMouseMove = (e: Konva.KonvaEventObject<MouseEvent>) => {
    if (!drawStartRef.current) return;
    const stage = e.target.getStage();
    const pos = stage?.getPointerPosition();
    if (!pos) return;

    const start = drawStartRef.current;
    const curX = Math.max(0, Math.min(stageSize.width, pos.x));
    const curY = Math.max(0, Math.min(stageSize.height, pos.y));
    setDraftBox({
      x: Math.min(start.x, curX),
      y: Math.min(start.y, curY),
      w: Math.abs(curX - start.x),
      h: Math.abs(curY - start.y),
    });
  };

  const handleMouseUp = () => {
    if (!drawStartRef.current || !draftBox) {
      drawStartRef.current = null;
      setDraftBox(null);
      return;
    }

    if (draftBox.w >= 16 && draftBox.h >= 16) {
      if (boxes.length >= MAX_CROP_BOXES) {
        message.warning(`单次最多批量提交 ${MAX_CROP_BOXES} 道切题框`);
      } else {
        const id = `box_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`;
        const nextBox: CropBox = {
          id,
          x: clamp01(draftBox.x / stageSize.width),
          y: clamp01(draftBox.y / stageSize.height),
          w: clamp01(draftBox.w / stageSize.width),
          h: clamp01(draftBox.h / stageSize.height),
          label: `题 #${boxes.length + 1}`,
        };
        onChange([...boxes, nextBox]);
        setSelectedId(id);
      }
    }

    drawStartRef.current = null;
    setDraftBox(null);
  };

  const updateBoxAt = (index: number, nextPx: { x: number; y: number; w: number; h: number }) => {
    const x = Math.max(0, Math.min(stageSize.width - 10, nextPx.x));
    const y = Math.max(0, Math.min(stageSize.height - 10, nextPx.y));
    const w = Math.max(14, Math.min(stageSize.width - x, nextPx.w));
    const h = Math.max(14, Math.min(stageSize.height - y, nextPx.h));

    const next = boxes.map((item, i) =>
      i === index
        ? {
            ...item,
            x: clamp01(x / stageSize.width),
            y: clamp01(y / stageSize.height),
            w: clamp01(w / stageSize.width),
            h: clamp01(h / stageSize.height),
          }
        : item
    );
    onChange(next);
  };

  const handleAddSingleFullPage = () => {
    if (boxes.length >= MAX_CROP_BOXES) {
      message.warning(`单次最多批量提交 ${MAX_CROP_BOXES} 道切题框`);
      return;
    }
    const id = `box_full_${Date.now()}`;
    onChange([...boxes, { id, x: 0.02, y: 0.02, w: 0.96, h: 0.96, label: "整页选区" }]);
    setSelectedId(id);
  };

  const handleDeleteSelected = () => {
    if (!selectedId) return;
    onChange(boxes.filter((b) => b.id !== selectedId));
    setSelectedId(null);
  };

  const handleRemoveByIndex = (idx: number) => {
    const targetId = boxes[idx]?.id;
    onChange(boxes.filter((_, i) => i !== idx));
    if (targetId && selectedId === targetId) setSelectedId(null);
  };

  return (
    <div ref={wrapperRef} className="w-full">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-lg bg-slate-100/90 px-3 py-2.5 border border-slate-200">
        <div className="flex items-center gap-2 text-xs text-slate-600">
          <Tag color="blue" className="m-0 font-semibold">
            已切出 {boxes.length} 题
          </Tag>
          <span>推荐使用「全页自动按题切分」，或按住鼠标左键手动框选任意单题</span>
        </div>
        <Space size="small" wrap>
          {onAutoSegment && (
            <Tooltip title="自动识别整页题号与版面边界，将每道题分别框选裁剪为独立题目">
              <Button
                size="small"
                type="primary"
                icon={<ScissorOutlined />}
                loading={segmenting}
                onClick={onAutoSegment}
              >
                全页自动按题切分
              </Button>
            </Tooltip>
          )}
          <Tooltip title="仅当整张图只有 1 道大题时使用单框全选（提交时如检测到多题仍会自动拆分）">
            <Button size="small" icon={<ExpandOutlined />} onClick={handleAddSingleFullPage}>
              整页单框
            </Button>
          </Tooltip>
          <Button
            size="small"
            danger
            icon={<DeleteOutlined />}
            disabled={!selectedId}
            onClick={handleDeleteSelected}
          >
            删除选中
          </Button>
          <Button
            size="small"
            icon={<ClearOutlined />}
            disabled={boxes.length === 0}
            onClick={() => {
              onChange([]);
              setSelectedId(null);
            }}
          >
            清空全部
          </Button>
        </Space>
      </div>

      {/* 已切分单题快捷芯片条：一眼看清每一道切出的题，点击 × 可直接剔除做对的题 */}
      {boxes.length > 0 && (
        <div className="mb-3 flex flex-wrap items-center gap-1.5 px-1">
          <span className="text-xs text-slate-500 mr-1">当前切题列表（点 × 剔除不需要入库的题）：</span>
          {boxes.map((b, idx) => {
            const boxId = b.id || `idx_${idx}`;
            const label = b.label || `题 #${idx + 1}`;
            const isSelected = selectedId === boxId;
            return (
              <Tag
                key={boxId}
                closable
                color={isSelected ? "blue" : "default"}
                onClick={() => setSelectedId(boxId)}
                onClose={(e) => {
                  e.preventDefault();
                  handleRemoveByIndex(idx);
                }}
                className="cursor-pointer m-0"
              >
                {label}
              </Tag>
            );
          })}
        </div>
      )}

      <div className="flex justify-center overflow-auto rounded-xl border border-slate-200 bg-slate-200/60 p-2">
        <Stage
          width={stageSize.width}
          height={stageSize.height}
          onMouseDown={handleMouseDown}
          onMouseMove={handleMouseMove}
          onMouseUp={handleMouseUp}
          className="cursor-crosshair shadow-md bg-white rounded"
        >
          <Layer>
            {imgObj && (
              <KonvaImage
                name="paper-bg-image"
                image={imgObj}
                width={stageSize.width}
                height={stageSize.height}
              />
            )}

            {boxes.map((box, idx) => {
              const boxId = box.id || `idx_${idx}`;
              const color = BOX_COLORS[idx % BOX_COLORS.length];
              const pxX = box.x * stageSize.width;
              const pxY = box.y * stageSize.height;
              const pxW = box.w * stageSize.width;
              const pxH = box.h * stageSize.height;
              const badgeText = box.label || `题 #${idx + 1}`;
              const badgeW = Math.max(54, badgeText.length * 13 + 14);
              const badgeY = pxY >= 24 ? pxY - 22 : pxY;

              return (
                <Group key={boxId}>
                  <Rect
                    ref={(node) => {
                      rectRefs.current[boxId] = node;
                    }}
                    x={pxX}
                    y={pxY}
                    width={pxW}
                    height={pxH}
                    stroke={color}
                    strokeWidth={selectedId === boxId ? 3 : 2}
                    fill={`${color}18`}
                    draggable
                    onClick={() => setSelectedId(boxId)}
                    onTap={() => setSelectedId(boxId)}
                    onDragEnd={(e) => {
                      updateBoxAt(idx, {
                        x: e.target.x(),
                        y: e.target.y(),
                        w: pxW,
                        h: pxH,
                      });
                    }}
                    onTransformEnd={(e) => {
                      const node = e.target;
                      const sx = node.scaleX();
                      const sy = node.scaleY();
                      node.scaleX(1);
                      node.scaleY(1);
                      updateBoxAt(idx, {
                        x: node.x(),
                        y: node.y(),
                        w: Math.max(16, node.width() * sx),
                        h: Math.max(16, node.height() * sy),
                      });
                    }}
                  />
                  {/* 左上角题号徽章 */}
                  <Rect x={pxX} y={badgeY} width={badgeW} height={22} fill={color} cornerRadius={[4, 4, 0, 0]} />
                  <Text
                    x={pxX + 7}
                    y={badgeY + 4}
                    text={badgeText}
                    fontSize={12}
                    fontStyle="bold"
                    fill="#ffffff"
                    listening={false}
                  />
                </Group>
              );
            })}

            {draftBox && draftBox.w > 2 && draftBox.h > 2 && (
              <Rect
                x={draftBox.x}
                y={draftBox.y}
                width={draftBox.w}
                height={draftBox.h}
                stroke="#2563eb"
                strokeWidth={2}
                dash={[6, 4]}
                fill="rgba(37, 99, 235, 0.14)"
                listening={false}
              />
            )}

            <Transformer
              ref={trRef}
              rotateEnabled={false}
              boundBoxFunc={(oldBox, newBox) => {
                if (newBox.width < 16 || newBox.height < 16) return oldBox;
                return newBox;
              }}
            />
          </Layer>
        </Stage>
      </div>
    </div>
  );
};
