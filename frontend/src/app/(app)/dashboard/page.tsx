"use client";

import Dashboard from "@/components/dashboard/Dashboard";
import { useMe } from "@/lib/hooks";

export default function DashboardPage() {
  const { data: me } = useMe();
  if (!me) return null;
  return <Dashboard me={me} />;
}
