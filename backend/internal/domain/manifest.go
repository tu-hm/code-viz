package domain

import "time"

type Manifest struct {
	ID             string
	DisplayName    string
	EditorMode     string
	Enabled        bool
	Image          string
	SourceFile     string
	Build          *Build
	TraceCmd       []string
	TraceEnv       []string
	AllowedModules []string
	Capabilities   Capabilities
}

type Build struct {
	Cmd                   []string
	SafetyFlags           []string
	Env                   []string
	Timeout               time.Duration
	UnsupportedModuleExit int
}

type Capabilities struct {
	ReturnValues  bool
	Pointers      bool
	Exceptions    bool
	StartAtLines  bool
	CaptureRanges bool
}
