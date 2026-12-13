import { Loader2, Sparkles } from "lucide-react";

interface IdleViewProps {
  message: string;
  updatedAt: string;
}

export function IdleView({ message, updatedAt }: IdleViewProps) {
  return (
    <div className="flex min-h-[70vh] flex-col items-center justify-center px-6 text-center">
      <div className="relative mb-6 flex h-16 w-16 items-center justify-center rounded-2xl bg-indigo-500/15 ring-1 ring-indigo-500/30">
        <Loader2 className="h-8 w-8 animate-spin text-indigo-400" />
        <Sparkles className="absolute -right-1.5 -top-1.5 h-5 w-5 text-amber-400" />
      </div>
      <h2 className="text-xl font-semibold text-slate-100">Agent 正在处理中</h2>
      <p className="mt-2 max-w-lg text-sm leading-relaxed text-slate-400">
        {message || "已收到你的提交，AI Agent 正在执行运镜、渲染或修剪。无需关闭此标签页，新版本就绪后会自动热刷新。"}
      </p>
      {updatedAt && (
        <span className="mt-6 rounded-full bg-slate-900 px-3 py-1 text-xs text-slate-500 ring-1 ring-slate-800">
          最后状态更新：{new Date(updatedAt).toLocaleTimeString()}
        </span>
      )}
    </div>
  );
}
