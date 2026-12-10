import type { Metadata } from "next";
import { ManimatorStudio } from "@/components/ManimatorStudio";

export const metadata: Metadata = {
  title: "Studio | Manimator",
  description:
    "Generate, inspect, and iterate on verified Manim Community v0.19 animations inside Manimator Studio.",
};

export default function StudioPage() {
  return <ManimatorStudio />;
}
