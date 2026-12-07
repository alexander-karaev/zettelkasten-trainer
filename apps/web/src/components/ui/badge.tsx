import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

const badgeVariants = cva(
  "inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-semibold text-white",
  {
    variants: {
      variant: {
        default: "bg-[hsl(var(--primary))] text-[hsl(var(--primary-foreground))]",
        secondary: "bg-[hsl(var(--secondary))] text-[hsl(var(--secondary-foreground))]",
        outline: "border border-[hsl(var(--border))] bg-transparent text-[hsl(var(--foreground))]",
        again: "bg-[hsl(var(--grade-again))]",
        hard: "bg-[hsl(var(--grade-hard))]",
        good: "bg-[hsl(var(--grade-good))]",
        easy: "bg-[hsl(var(--grade-easy))]",
      },
    },
    defaultVariants: { variant: "default" },
  },
);

export interface BadgeProps extends React.HTMLAttributes<HTMLSpanElement>, VariantProps<typeof badgeVariants> {}

export function Badge({ className, variant, ...props }: BadgeProps) {
  return <span className={cn(badgeVariants({ variant, className }))} {...props} />;
}

const GRADE_BADGE_VARIANT: Record<string, BadgeProps["variant"]> = {
  Again: "again",
  Hard: "hard",
  Good: "good",
  Easy: "easy",
};

export function GradeBadge({ label, title }: { label: string; title?: string }) {
  return (
    <Badge variant={GRADE_BADGE_VARIANT[label] ?? "outline"} title={title} data-testid="grade-badge">
      {label}
    </Badge>
  );
}
