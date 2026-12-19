"use client";

import Link from "next/link";
import { useMe } from "@/lib/hooks";
import { cn } from "../ui";

/** "Open dashboard" for someone already signed in, "Sign in" for everyone else. */
export default function SignInButton({ size = "md" }: { size?: "md" | "lg" }) {
  const { data: me } = useMe();
  const signedIn = Boolean(me);
  return (
    <Link
      href={signedIn ? "/dashboard" : "/login"}
      className={cn(
        "inline-flex items-center justify-center rounded-lg bg-accent font-medium text-white transition-colors hover:bg-accent-strong",
        size === "lg" ? "h-11 px-5 text-[15px]" : "h-9 px-4 text-sm",
      )}
    >
      {signedIn ? "Open dashboard" : "Sign in"}
    </Link>
  );
}
