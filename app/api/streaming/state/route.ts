import { NextResponse } from "next/server";

export async function GET() {
  try {
    const upstream = process.env.STREAMING_STATE_URL ?? "http://streaming:8000/state";
    const response = await fetch(upstream, {
      cache: "no-store",
    });
    if (!response.ok) {
      return NextResponse.json({ status: "offline" }, { status: 503 });
    }
    return NextResponse.json(await response.json());
  } catch {
    return NextResponse.json({ status: "offline" }, { status: 503 });
  }
}
