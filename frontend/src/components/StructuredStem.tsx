/** 结构化题干渲染器：自动识别 A/B/C/D 选择题选项并排版为清晰双列选项卡片，配合 KaTeX 公式舒适阅读 */

import React, { useMemo } from "react";
import { MarkdownKatex } from "./MarkdownKatex";

interface StructuredStemProps {
  stem: string;
}

interface ParsedOption {
  letter: string;
  body: string;
}

function parseStemAndOptions(raw: string): { mainStem: string; options: ParsedOption[] } {
  const lines = (raw || "").split(/\r?\n/);
  const stemLines: string[] = [];
  const options: ParsedOption[] = [];
  const optRe = /^\s*([A-D])[\.、．]\s*(.+)$/;

  for (const line of lines) {
    const m = line.match(optRe);
    if (m) {
      options.push({ letter: m[1], body: m[2].trim() });
    } else if (options.length > 0 && line.trim()) {
      // 续行拼接到最后一个选项
      options[options.length - 1].body += `\n${line.trim()}`;
    } else {
      stemLines.push(line);
    }
  }

  // 仅当解析出至少 2 个规范选项时才启用选项卡片排版
  if (options.length < 2) {
    return { mainStem: raw, options: [] };
  }
  return { mainStem: stemLines.join("\n").trim(), options };
}

export const StructuredStem: React.FC<StructuredStemProps> = ({ stem }) => {
  const { mainStem, options } = useMemo(() => parseStemAndOptions(stem), [stem]);

  return (
    <div className="space-y-3">
      <div className="text-[15px] leading-7 text-slate-800">
        <MarkdownKatex content={mainStem} />
      </div>

      {options.length > 0 && (
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 pt-1">
          {options.map((opt) => (
            <div
              key={opt.letter}
              className="flex items-start gap-2.5 rounded-lg border border-slate-200 bg-slate-50/80 px-3 py-2 text-sm"
            >
              <span className="w-6 h-6 rounded-full bg-blue-600/10 text-blue-700 font-bold text-xs flex items-center justify-center shrink-0 mt-0.5">
                {opt.letter}
              </span>
              <div className="flex-1 min-w-0">
                <MarkdownKatex content={opt.body} className="text-slate-700" />
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
};
