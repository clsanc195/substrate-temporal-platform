package session

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"time"

	ateapi "go.ate.dev/substrate/api/ateapi/v1"
	"go.temporal.io/sdk/activity"
	"go.temporal.io/sdk/temporal"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"

	"substrate-temporal-poc/internal/substrate"
)

// ActorRef names one actor. Name doubles as the Temporal workflow ID.
type ActorRef struct {
	Atespace string
	Name     string
	Template string
}

type Placement struct {
	Resumed   bool   // false when the actor was already running
	WorkerPod string // the Substrate worker pod now hosting the actor
	Node      string
}

type TurnRequest struct {
	Actor       ActorRef
	TurnID      string
	Input       string
	WorkSeconds int
}

type TurnResult struct {
	Output     string
	InstanceID string // identity held in the agent's memory; unchanged across suspends
	TurnCount  int    // turns the agent remembers, from its own memory
}

// Activities holds the Substrate client. Every method is safe to retry.
type Activities struct {
	Substrate *substrate.Client
}

func ref(a ActorRef) *ateapi.ObjectRef {
	return &ateapi.ObjectRef{Atespace: a.Atespace, Name: a.Name}
}

func (a *Activities) CreateActor(ctx context.Context, actor ActorRef) error {
	_, err := a.Substrate.Control.CreateActor(ctx, &ateapi.CreateActorRequest{
		Actor: &ateapi.Actor{
			Metadata:      &ateapi.ResourceMetadata{Atespace: actor.Atespace, Name: actor.Name},
			ActorTemplate: &ateapi.ObjectRef{Atespace: actor.Atespace, Name: actor.Template},
		},
	})
	switch status.Code(err) {
	case codes.OK, codes.AlreadyExists:
		return nil
	case codes.InvalidArgument, codes.NotFound, codes.PermissionDenied:
		return temporal.NewNonRetryableApplicationError("create actor rejected", "CreateRejected", err)
	}
	return err
}

// ResumeActor restores the actor onto a warm worker. A crashed actor is first
// reverted to its last durable snapshot, which is the documented recovery path.
func (a *Activities) ResumeActor(ctx context.Context, actor ActorRef) (Placement, error) {
	resp, err := a.Substrate.Control.ResumeActor(ctx, &ateapi.ResumeActorRequest{Actor: ref(actor)})
	if status.Code(err) == codes.FailedPrecondition {
		cur, gerr := a.Substrate.Control.GetActor(ctx, &ateapi.GetActorRequest{Actor: ref(actor)})
		if gerr == nil && cur.GetStatus().GetState() == ateapi.ActorState_ACTOR_STATE_CRASHED {
			activity.GetLogger(ctx).Warn("actor crashed; reverting to last snapshot", "actor", actor.Name)
			if _, rerr := a.Substrate.Control.RevertActor(ctx, &ateapi.RevertActorRequest{Actor: ref(actor)}); rerr != nil {
				return Placement{}, fmt.Errorf("revert crashed actor: %w", rerr)
			}
			resp, err = a.Substrate.Control.ResumeActor(ctx, &ateapi.ResumeActorRequest{Actor: ref(actor)})
		}
	}
	if err != nil {
		// RESOURCE_EXHAUSTED (no warm worker free) lands here and is retried
		// by Temporal with backoff.
		return Placement{}, err
	}
	wa := resp.GetActor().GetStatus().GetWorkerAssignment()
	return Placement{Resumed: resp.GetResumed(), WorkerPod: wa.GetWorkerPod(), Node: wa.GetNodeName()}, nil
}

// SuspendActor waits for the snapshot to reach object storage. The default
// asynchronous mode returns earlier and can lose state if the node dies.
func (a *Activities) SuspendActor(ctx context.Context, actor ActorRef) error {
	_, err := a.Substrate.Control.SuspendActor(ctx, &ateapi.SuspendActorRequest{
		Actor:   ref(actor),
		Options: &ateapi.SuspendOptions{Mode: ateapi.DurabilityMode_DURABILITY_MODE_SYNCHRONOUS},
	})
	return err
}

func (a *Activities) DeleteActor(ctx context.Context, actor ActorRef) error {
	_, err := a.Substrate.Control.DeleteActor(ctx, &ateapi.DeleteActorRequest{Actor: ref(actor)})
	if status.Code(err) == codes.NotFound {
		return nil
	}
	return err
}

// RunTurn posts a turn to the agent and polls until it finishes, heartbeating
// so Temporal notices quickly if this worker dies. The agent treats the turn
// ID as an idempotency key, so a retry re-attaches to the turn in progress
// instead of starting the work again.
func (a *Activities) RunTurn(ctx context.Context, req TurnRequest) (TurnResult, error) {
	body, _ := json.Marshal(map[string]any{"id": req.TurnID, "input": req.Input, "work_seconds": req.WorkSeconds})
	code, out, err := a.Substrate.CallActor(ctx, req.Actor.Atespace, req.Actor.Name, http.MethodPost, "/turn", body)
	if err != nil {
		return TurnResult{}, fmt.Errorf("post turn: %w", err)
	}
	if code == http.StatusBadRequest {
		return TurnResult{}, temporal.NewNonRetryableApplicationError("agent rejected turn: "+string(out), "TurnRejected", nil)
	}
	if code != http.StatusOK && code != http.StatusAccepted {
		return TurnResult{}, fmt.Errorf("post turn: HTTP %d: %s", code, out)
	}

	tick := time.NewTicker(time.Second)
	defer tick.Stop()
	for {
		code, out, err := a.Substrate.CallActor(ctx, req.Actor.Atespace, req.Actor.Name, http.MethodGet, "/turn/"+req.TurnID, nil)
		if err != nil {
			return TurnResult{}, fmt.Errorf("poll turn: %w", err)
		}
		if code != http.StatusOK {
			// 404 means the agent no longer knows the turn (its state was
			// rolled back). Failing here makes Temporal retry, which re-posts.
			return TurnResult{}, fmt.Errorf("poll turn: HTTP %d: %s", code, out)
		}
		var t struct {
			Status     string `json:"status"`
			Output     string `json:"output"`
			Progress   int    `json:"progress"`
			InstanceID string `json:"instance_id"`
			TurnCount  int    `json:"turn_count"`
		}
		if err := json.Unmarshal(out, &t); err != nil {
			return TurnResult{}, fmt.Errorf("decode turn: %w", err)
		}
		if t.Status == "done" {
			return TurnResult{Output: t.Output, InstanceID: t.InstanceID, TurnCount: t.TurnCount}, nil
		}
		activity.RecordHeartbeat(ctx, t.Progress)
		select {
		case <-ctx.Done():
			return TurnResult{}, ctx.Err()
		case <-tick.C:
		}
	}
}
