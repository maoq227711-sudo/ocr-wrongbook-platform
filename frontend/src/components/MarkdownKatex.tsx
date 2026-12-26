/** 安全 Markdown + KaTeX 数学公式实时渲染组件（显式锁定 trust:false + 抗 DoS 上限 + 防占位符碰撞） */

import React, { useMemo } from "react";
import katex from "katex";
import "katex/dist/katex.min.css";

interface MarkdownKatexProps {
  content: unknown;
  className?: string;
}

function escapeHtml(raw: string): string {
  return raw
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function renderLatex(expr: string, displayMode: boolean): string {
  try {
    return katex.renderToString(expr.trim(), {
      displayMode,
      throwOnError: false,
      strict: false,
      trust: false,
      maxSize: 10,
      maxExpand: 200,
    });
  } catch {
    return `<code class="text-rose-600">${escapeHtml(expr)}</code>`;
  }
}

export const MarkdownKatex: React.FC<MarkdownKatexProps> = ({ content, className = "" }) => {
  const renderedHtml = useMemo(() => {
    const text = typeof content === "string" ? content : content == null ? "" : String(content);
    if (!text) return '<span class="text-slate-400">暂无内容</span>';

    // 使用确定性私用区占位前缀（动态防碰撞），保持纯函数幂等渲染
    let sentinel = "\uE000MK_";
    while (text.includes(sentinel)) {
      sentinel += "X";
    }
    sentinel += "_";
    const placeholders: string[] = [];
    const put = (html: string) => {
      const idx = placeholders.length;
      placeholders.push(html);
      return `${sentinel}${idx}\uE001`;
    };

    // 第一步：提取 $$...$$ 块级公式，再线性扫描 $...$ 行内公式（不使用正则后行断言，全浏览器兼容）
    const processed = text.replace(/\$\$([\s\S]+?)\$\$/g, (_m, expr: string) => put(renderLatex(expr, true)));

    let out = "";
    let i = 0;
    while (i < processed.length) {
      if (processed[i] === "\\" && processed[i + 1] === "$") {
        out += "$";
        i += 2;
        continue;
      }
      if (processed[i] === "$") {
        const end = processed.indexOf("$", i + 1);
        if (end > i + 1 && !processed.slice(i + 1, end).includes("\n")) {
          const expr = processed.slice(i + 1, end);
          out += put(renderLatex(expr, false));
          i = end + 1;
          continue;
        }
      }
      out += processed[i];
      i += 1;
    }

    // 第二步：先提取行内代码再转义 HTML 与渲染加粗，彻底避免标签交叉嵌套与 XSS
    let safe = escapeHtml(out);
    safe = safe.replace(/`([^`\n]+?)`/g, (_m, code: string) =>
      put(`<code class="px-1 py-0.5 rounded bg-slate-100 text-slate-800 text-xs">${code}</code>`)
    );
    safe = safe.replace(/\*\*([^*\n]+?)\*\*/g, "<strong>$1</strong>");
    safe = safe.replace(/\r\n|\n/g, "<br/>");

    // 第三步：还原公式与行内代码占位符
    const restoreRe = new RegExp(`${sentinel}(\\d+)\uE001`, "g");
    return safe.replace(restoreRe, (_m, idxStr: string) => placeholders[Number(idxStr)] || "");
  }, [content]);

  return (
    <div
      className={`text-slate-800 leading-relaxed break-words ${className}`}
      dangerouslySetInnerHTML={{ __html: renderedHtml }}
    />
  );
};
