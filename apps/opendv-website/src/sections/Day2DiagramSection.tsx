import type React from "react";
import { DiagramShell } from "../components/DiagramShell";
import { DAY2_DIAGRAM } from "../data/day2-diagram-data";
import { SITE_ROUTES } from "../data/site-data";
import {
	Day2View1Svg,
	Day2View2Svg,
	Day2View3Svg,
} from "../illustrations/Day2DiagramSvg";
import { withBase } from "../lib/base-path";

export function Day2DiagramSection({
	basePath,
}: {
	readonly basePath?: string | undefined;
}): React.JSX.Element {
	return (
		<section id="resilience" className="band">
			<div className="wrap">
				<div className="section-head">
					<div className="section-head-copy">
						<p className="eyebrow">Diagram 3 · Day-2 Wave Evolution</p>
						<h2>
							Absorb new feeds &amp; restatements with zero ALTER rewrites
						</h2>
						<p className="prose">
							See how sealed Wave 1 tables remain locked while Wave 2 ESG
							metrics and Wave 3 EU Custody LEI + bi-temporal NAV restatements
							attach additively.
						</p>
					</div>
				</div>

				<DiagramShell
					data={DAY2_DIAGRAM}
					basePath={basePath}
					view1Svg={<Day2View1Svg />}
					view2Svg={<Day2View2Svg />}
					view3Svg={<Day2View3Svg />}
				/>

				<div className="blog-go-deeper">
					<span>
						<strong>Go Deeper:</strong> Read how Wave-1 Schema Lock, EXT
						satellites, and Same-As Links prevent destructive ALTER rewrites.
					</span>
					<a href={withBase(SITE_ROUTES.whitepaper, basePath)}>
						Read the V2 Technical Whitepaper →
					</a>
				</div>
			</div>
		</section>
	);
}
