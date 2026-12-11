import { Component, type ErrorInfo, type ReactNode } from "react";

export interface ViewErrorBoundaryProps {
	resetKey: string;
	children?: ReactNode;
}

interface ViewErrorBoundaryState {
	error: Error | null;
}

export class ViewErrorBoundary extends Component<
	ViewErrorBoundaryProps,
	ViewErrorBoundaryState
> {
	override state: ViewErrorBoundaryState = { error: null };

	static getDerivedStateFromError(error: Error): ViewErrorBoundaryState {
		return { error };
	}

	override componentDidCatch(error: Error, info: ErrorInfo): void {
		console.error("[Open-DV ViewErrorBoundary]", error, info);
	}

	override componentDidUpdate(prevProps: ViewErrorBoundaryProps): void {
		if (
			prevProps.resetKey !== this.props.resetKey &&
			this.state.error !== null
		) {
			this.setState({ error: null });
		}
	}

	override render(): ReactNode {
		if (this.state.error) {
			return (
				<div className="banner banner-danger stack-sm" role="alert">
					<div>
						<strong>View Render Error:</strong>{" "}
						{this.state.error.message || "Unexpected rendering failure."}
					</div>
					<div>
						<button
							type="button"
							className="btn btn-sm"
							onClick={() => this.setState({ error: null })}
						>
							Retry View
						</button>
					</div>
				</div>
			);
		}
		return this.props.children;
	}
}
