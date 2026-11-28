// Command worker is the Temporal worker for agent sessions. It runs the
// AgentSession workflow and the activities that drive Substrate.
package main

import (
	"log/slog"
	"os"

	"go.temporal.io/sdk/activity"
	"go.temporal.io/sdk/client"
	tlog "go.temporal.io/sdk/log"
	"go.temporal.io/sdk/worker"
	"go.temporal.io/sdk/workflow"

	"substrate-temporal-poc/internal/session"
	"substrate-temporal-poc/internal/substrate"
)

func main() {
	logger := slog.New(slog.NewJSONHandler(os.Stdout, nil))
	slog.SetDefault(logger)

	sub, err := substrate.New(substrate.ConfigFromEnv())
	if err != nil {
		slog.Error("substrate client", "err", err)
		os.Exit(1)
	}
	defer sub.Close()

	addr := os.Getenv("TEMPORAL_ADDRESS")
	if addr == "" {
		addr = "temporal.platform.svc:7233"
	}
	tc, err := client.Dial(client.Options{HostPort: addr, Logger: tlog.NewStructuredLogger(logger)})
	if err != nil {
		slog.Error("temporal client", "addr", addr, "err", err)
		os.Exit(1)
	}
	defer tc.Close()

	w := worker.New(tc, session.TaskQueue, worker.Options{})
	w.RegisterWorkflowWithOptions(session.AgentSession, workflow.RegisterOptions{Name: session.WorkflowName})
	acts := &session.Activities{Substrate: sub}
	w.RegisterActivityWithOptions(acts.CreateActor, activity.RegisterOptions{Name: "CreateActor"})
	w.RegisterActivityWithOptions(acts.ResumeActor, activity.RegisterOptions{Name: "ResumeActor"})
	w.RegisterActivityWithOptions(acts.SuspendActor, activity.RegisterOptions{Name: "SuspendActor"})
	w.RegisterActivityWithOptions(acts.DeleteActor, activity.RegisterOptions{Name: "DeleteActor"})
	w.RegisterActivityWithOptions(acts.RunTurn, activity.RegisterOptions{Name: "RunTurn"})

	slog.Info("worker starting", "temporal", addr, "task_queue", session.TaskQueue)
	if err := w.Run(worker.InterruptCh()); err != nil {
		slog.Error("worker stopped", "err", err)
		os.Exit(1)
	}
}
