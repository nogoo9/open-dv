import type React from "react";

/** Click-to-load YouTube privacy facade (youtube-nocookie.com) + external link. */
export function YoutubeFacade({
	ytId,
	title,
	posterUrl,
	posterAlt,
	triggerLabel,
	radius = "10px",
}: {
	readonly ytId: string;
	readonly title: string;
	readonly posterUrl: string;
	readonly posterAlt: string;
	readonly triggerLabel: string;
	readonly radius?: string | undefined;
}): React.JSX.Element {
	return (
		<div className="youtube-facade" data-youtube-host="true">
			<img
				src={posterUrl}
				width={1280}
				height={720}
				alt={posterAlt}
				style={{ width: "100%", height: "auto", borderRadius: radius }}
			/>
			<div className="btn-row" style={{ marginBlockEnd: 0 }}>
				<button
					type="button"
					className="btn btn-primary"
					data-youtube-trigger="true"
					data-youtube-id={ytId}
					data-youtube-title={title}
				>
					{triggerLabel}
				</button>
				<a
					className="btn btn-secondary"
					href={`https://youtu.be/${ytId}`}
					target="_blank"
					rel="noopener noreferrer"
				>
					Watch on YouTube
				</a>
			</div>
		</div>
	);
}
