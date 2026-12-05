import type { TutorialItem, VideoChaptersManifest } from "./diagram-schema";
import tutorialsData from "./tutorials-data.json";
import chaptersData from "./video-chapters.json";

export const VIDEO_CHAPTERS: VideoChaptersManifest = chaptersData;
export const WORKBENCH_TUTORIALS: readonly TutorialItem[] = tutorialsData;
