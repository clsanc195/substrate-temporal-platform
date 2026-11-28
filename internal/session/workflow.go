// Package session holds the durable orchestration for one agent session:
// one Temporal workflow drives one Substrate actor, and they share a name.
package session

import (
	"fmt"
	"regexp"
	"time"

	"go.temporal.io/sdk/temporal"
	"go.temporal.io/sdk/workflow"
)

const (
	TaskQueue    = "agent-sessions"
	SignalTurn   = "turn"
	SignalEnd    = "end"
	QueryStatus  = "status"
	WorkflowName = "AgentSession"
)

type Input struct {
	Atespace string
	Template string
	// IdleSuspendSeconds is how long the actor stays running after a turn
	// before the workflow suspends it. Substrate does not suspend idle actors
	// on its own, so this timer is what frees the worker.
	IdleSuspendSeconds int
}

type TurnSignal struct {
	Input       string
	WorkSeconds int
}

type TurnRecord struct {
	ID         string
	Input      string
	Output     string
	Error      string
	WorkerPod  string // Substrate worker that hosted the actor for this turn
	Resumed    bool   // whether this turn had to wake the actor
	InstanceID string // from the agent's memory; constant for the life of the actor
}

type Status struct {
	Actor      string
	ActorState string // created | running | suspended | deleted
	Turns      []TurnRecord
	Resumes    int
	Suspends   int
	// AgentTurnCount is the turn count reported from the agent's own memory.
	// It matching len(Turns) after suspends is the proof that RAM survived.
	AgentTurnCount int
}

var dns1123 = regexp.MustCompile(`^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$`)

func AgentSession(ctx workflow.Context, in Input) (st Status, err error) {
	info := workflow.GetInfo(ctx)
	name := info.WorkflowExecution.ID
	if !dns1123.MatchString(name) {
		return Status{}, temporal.NewNonRetryableApplicationError(
			"workflow ID is used as the actor name and must be a lowercase DNS label", "BadName", nil)
	}
	if in.IdleSuspendSeconds <= 0 {
		in.IdleSuspendSeconds = 30
	}
	actor := ActorRef{Atespace: in.Atespace, Name: name, Template: in.Template}
	st = Status{Actor: in.Atespace + "/" + name, ActorState: "created"}

	if err := workflow.SetQueryHandler(ctx, QueryStatus, func() (Status, error) { return st, nil }); err != nil {
		return st, err
	}

	lifecycle := workflow.WithActivityOptions(ctx, workflow.ActivityOptions{
		StartToCloseTimeout: 3 * time.Minute,
		RetryPolicy:         &temporal.RetryPolicy{InitialInterval: time.Second, MaximumInterval: 20 * time.Second},
	})
	turnCtx := workflow.WithActivityOptions(ctx, workflow.ActivityOptions{
		StartToCloseTimeout: time.Hour,
		HeartbeatTimeout:    20 * time.Second,
		RetryPolicy:         &temporal.RetryPolicy{InitialInterval: time.Second, MaximumInterval: 15 * time.Second, MaximumAttempts: 8},
	})
	var acts *Activities

	// Whatever ends the workflow (end signal, cancellation, failure), remove
	// the actor. A disconnected context lets cleanup run after cancellation.
	defer func() {
		cleanup, cancel := workflow.NewDisconnectedContext(lifecycle)
		defer cancel()
		if err := workflow.ExecuteActivity(cleanup, acts.DeleteActor, actor).Get(cleanup, nil); err == nil {
			st.ActorState = "deleted"
		}
	}()

	if err := workflow.ExecuteActivity(lifecycle, acts.CreateActor, actor).Get(ctx, nil); err != nil {
		return st, fmt.Errorf("create actor: %w", err)
	}

	turnCh := workflow.GetSignalChannel(ctx, SignalTurn)
	endCh := workflow.GetSignalChannel(ctx, SignalEnd)
	running := false

	for {
		var (
			sig      TurnSignal
			gotTurn  bool
			gotEnd   bool
			idleFire bool
		)
		sel := workflow.NewSelector(ctx)
		sel.AddReceive(turnCh, func(c workflow.ReceiveChannel, _ bool) { c.Receive(ctx, &sig); gotTurn = true })
		sel.AddReceive(endCh, func(c workflow.ReceiveChannel, _ bool) { c.Receive(ctx, nil); gotEnd = true })

		// The idle timer only exists while the actor is running. While it is
		// suspended the workflow waits here with no timer, for as long as it
		// takes, consuming nothing.
		timerCtx, cancelTimer := workflow.WithCancel(ctx)
		if running {
			idle := workflow.NewTimer(timerCtx, time.Duration(in.IdleSuspendSeconds)*time.Second)
			sel.AddFuture(idle, func(f workflow.Future) { idleFire = f.Get(ctx, nil) == nil })
		}
		sel.Select(ctx)
		cancelTimer()
		if ctx.Err() != nil {
			return st, ctx.Err()
		}

		switch {
		case gotEnd:
			return st, nil

		case idleFire:
			if err := workflow.ExecuteActivity(lifecycle, acts.SuspendActor, actor).Get(ctx, nil); err != nil {
				return st, fmt.Errorf("suspend actor: %w", err)
			}
			running = false
			st.Suspends++
			st.ActorState = "suspended"

		case gotTurn:
			var place Placement
			if err := workflow.ExecuteActivity(lifecycle, acts.ResumeActor, actor).Get(ctx, &place); err != nil {
				return st, fmt.Errorf("resume actor: %w", err)
			}
			running = true
			st.ActorState = "running"
			if place.Resumed {
				st.Resumes++
			}

			rec := TurnRecord{
				ID:        fmt.Sprintf("%s-t%d", name, len(st.Turns)+1),
				Input:     sig.Input,
				WorkerPod: place.WorkerPod,
				Resumed:   place.Resumed,
			}
			var res TurnResult
			err := workflow.ExecuteActivity(turnCtx, acts.RunTurn, TurnRequest{
				Actor: actor, TurnID: rec.ID, Input: sig.Input, WorkSeconds: sig.WorkSeconds,
			}).Get(ctx, &res)
			if err != nil {
				// A failed turn is recorded, not fatal: the session stays
				// usable for the next turn.
				rec.Error = err.Error()
			} else {
				rec.Output, rec.InstanceID = res.Output, res.InstanceID
				st.AgentTurnCount = res.TurnCount
			}
			st.Turns = append(st.Turns, rec)
		}
	}
}
