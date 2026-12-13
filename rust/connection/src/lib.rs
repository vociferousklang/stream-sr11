//! Offline connection experiment. Only IPv4 loopback and the identity request
//! are supported. No discovery, playback writes or automatic loss recovery.
#![forbid(unsafe_code)]

pub mod runtime;
mod session;
use session::Session;
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::time::{Duration, Instant};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Reason {
    ClientRequest,
    PeerFin,
    PeerRst,
    Refused,
    ConnectTimeout,
    RequestTimeout,
    Eof,
    TransportError,
    ProtocolError,
    Cancelled,
}
impl Reason {
    fn retryable(self) -> bool {
        matches!(
            self,
            Self::PeerFin
                | Self::PeerRst
                | Self::Refused
                | Self::ConnectTimeout
                | Self::RequestTimeout
                | Self::Eof
                | Self::TransportError
        )
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Error {
    Busy,
    InvalidConfig,
    Closed(Reason),
    Poisoned,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Phase {
    Disconnected,
    Connecting,
    Backoff,
    Identified,
    Failed,
}

#[derive(Clone, Copy, Debug)]
pub struct State {
    pub phase: Phase,
    pub generation: u64,
    pub attempt: u32,
    pub reason: Option<Reason>,
    pub opened: Option<Instant>,
    pub activity: Option<Instant>,
    pub closed: Option<Instant>,
    pub retry_at: Option<Instant>,
}

impl State {
    pub fn current(&self, generation: u64) -> bool {
        runtime::current(self.phase == Phase::Identified, self.generation, generation)
    }
    fn end(&mut self, phase: Phase, reason: Reason) {
        self.phase = phase;
        self.closed = Some(Instant::now());
        self.reason = Some(reason);
        self.retry_at = None;
    }
}

#[derive(Clone, Copy, Debug)]
pub struct Policy {
    pub attempts: u32,
    pub initial: Duration,
    pub cap: Duration,
    pub multiplier: u32,
    pub timeout: Duration,
}
impl Default for Policy {
    fn default() -> Self {
        Self {
            attempts: 3,
            initial: Duration::from_secs(2),
            cap: Duration::from_secs(30),
            multiplier: 2,
            timeout: Duration::from_secs(5),
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Drain {
    RemoteEof,
    TimedOut,
    Failed(Reason),
}

/// An opaque capability. Arc identity prevents token reuse across supervisors.
#[derive(Debug)]
pub struct Owner(Arc<()>);

struct Slot {
    owner: Option<Owner>,
    session: Option<Session>,
    state: State,
}
impl Slot {
    fn authorize(&self, owner: Option<&Owner>) -> Result<(), Error> {
        match (&self.owner, owner) {
            (None, None) => Ok(()),
            (Some(a), Some(b)) if Arc::ptr_eq(&a.0, &b.0) => Ok(()),
            _ => Err(Error::Busy),
        }
    }
}

/// Hold the slot across connect, retries and release. Cancellation uses its
/// own gate so it can interrupt backoff even when the slot is occupied.
/// Lock order is slot then cancellation, never the reverse.
pub struct Supervisor {
    port: u16,
    policy: Policy,
    slot: Mutex<Slot>,
    cancelled: Mutex<bool>,
    wake: Condvar,
}

impl Supervisor {
    pub fn new(port: u16, policy: Policy) -> Result<Self, Error> {
        if port == 0
            || policy.attempts == 0
            || policy.initial > policy.cap
            || policy.multiplier == 0
            || policy.timeout.is_zero()
            || policy.timeout > Duration::from_secs(60)
            || policy.cap > Duration::from_secs(3600)
        {
            return Err(Error::InvalidConfig);
        }
        Ok(Self {
            port,
            policy,
            slot: Mutex::new(Slot {
                owner: None,
                session: None,
                state: State {
                    phase: Phase::Disconnected,
                    generation: 0,
                    attempt: 0,
                    reason: None,
                    opened: None,
                    activity: None,
                    closed: None,
                    retry_at: None,
                },
            }),
            cancelled: Mutex::new(false),
            wake: Condvar::new(),
        })
    }

    fn lock(&self) -> Result<MutexGuard<'_, Slot>, Error> {
        self.slot.lock().map_err(|_| Error::Poisoned)
    }
    pub fn snapshot(&self) -> Result<State, Error> {
        Ok(self.lock()?.state)
    }

    pub fn claim(&self) -> Result<Owner, Error> {
        let mut slot = self.lock()?;
        if slot.session.is_some() || slot.owner.is_some() {
            return Err(Error::Busy);
        }
        let token = Arc::new(());
        slot.owner = Some(Owner(token.clone()));
        Ok(Owner(token))
    }
    pub fn detach(&self, owner: &Owner) -> Result<(), Error> {
        let mut slot = self.lock()?;
        slot.authorize(Some(owner))?;
        if slot.session.is_some() {
            return Err(Error::Busy);
        }
        slot.owner = None;
        Ok(())
    }
    /// A metadata-only borrow. The socket never escapes the supervisor.
    pub fn attached_state(&self, owner: &Owner) -> Result<State, Error> {
        let slot = self.lock()?;
        slot.authorize(Some(owner))?;
        if slot.state.phase != Phase::Identified {
            return Err(Error::Busy);
        }
        Ok(slot.state)
    }
    pub fn cancel(&self) {
        *self.cancelled.lock().unwrap_or_else(|e| e.into_inner()) = true;
        self.wake.notify_all();
    }
    pub fn reset_cancellation(&self) -> Result<(), Error> {
        let _slot = self.lock()?;
        *self.cancelled.lock().map_err(|_| Error::Poisoned)? = false;
        Ok(())
    }
    fn stopped(&self) -> bool {
        self.cancelled.lock().map(|flag| *flag).unwrap_or(true)
    }
    pub fn connect(&self, owner: Option<&Owner>) -> Result<State, Error> {
        let mut slot = self.lock()?;
        slot.authorize(owner)?;
        if slot.session.is_some() {
            return Ok(slot.state);
        }
        if self.stopped() {
            return Err(Error::Closed(Reason::Cancelled));
        }
        let mut delay = self.policy.initial;
        for attempt in 1..=self.policy.attempts {
            if self.stopped() {
                slot.state.end(Phase::Disconnected, Reason::Cancelled);
                return Err(Error::Closed(Reason::Cancelled));
            }
            slot.state.phase = Phase::Connecting;
            slot.state.attempt = attempt;
            slot.state.closed = None;
            slot.state.reason = None;
            slot.state.retry_at = None;
            let result = Session::open(self.port, self.policy.timeout, || self.stopped());
            // Serialize cancellation and successful publication. A late
            // socket is dropped here if cancellation won the race.
            let flag = self.cancelled.lock().map_err(|_| Error::Poisoned)?;
            if *flag {
                slot.state.end(Phase::Disconnected, Reason::Cancelled);
                return Err(Error::Closed(Reason::Cancelled));
            }
            match result {
                Ok(session) => {
                    let now = Instant::now();
                    slot.session = Some(session);
                    slot.state.generation += 1;
                    slot.state.phase = Phase::Identified;
                    slot.state.opened = Some(now);
                    slot.state.activity = Some(now);
                    return Ok(slot.state);
                }
                Err(reason) if attempt == self.policy.attempts || !reason.retryable() => {
                    slot.state.end(Phase::Failed, reason);
                    return Err(Error::Closed(reason));
                }
                Err(reason) => {
                    slot.state.end(Phase::Backoff, reason);
                    slot.state.retry_at = Some(Instant::now() + delay);
                    let (cancelled, _) = self
                        .wake
                        .wait_timeout_while(flag, delay, |v| !*v)
                        .map_err(|_| Error::Poisoned)?;
                    if *cancelled {
                        slot.state.end(Phase::Disconnected, Reason::Cancelled);
                        return Err(Error::Closed(Reason::Cancelled));
                    }
                    delay = delay
                        .saturating_mul(self.policy.multiplier)
                        .min(self.policy.cap);
                }
            }
        }
        unreachable!("positive attempt count with final error handled")
    }

    pub fn quiet(&self, owner: &Owner, generation: u64) -> Result<bool, Error> {
        let mut slot = self.lock()?;
        slot.authorize(Some(owner))?;
        if !slot.state.current(generation) {
            return Err(Error::Busy);
        }
        match slot.session.as_ref().ok_or(Error::Busy)?.quiet() {
            Ok(quiet) => Ok(quiet),
            Err(reason) => {
                slot.state.end(Phase::Disconnected, reason);
                Err(Error::Closed(reason))
            }
        }
    }

    /// Exclusive bounded read. Old generations must not consume new events.
    pub fn receive(
        &self,
        owner: &Owner,
        generation: u64,
        timeout: Duration,
    ) -> Result<Option<sr11_decoder::Frame>, Error> {
        if timeout > Duration::from_millis(250) {
            return Err(Error::InvalidConfig);
        }
        let mut slot = self.lock()?;
        slot.authorize(Some(owner))?;
        if !slot.state.current(generation) {
            return Err(Error::Busy);
        }
        match slot.session.as_mut().ok_or(Error::Busy)?.receive(timeout) {
            Ok(frame) => {
                if frame.is_some() {
                    slot.state.activity = Some(Instant::now())
                }
                Ok(frame)
            }
            Err(reason) => {
                slot.state.end(Phase::Disconnected, reason);
                Err(Error::Closed(reason))
            }
        }
    }

    pub fn note_activity(&self, owner: Option<&Owner>, generation: u64) -> Result<State, Error> {
        let mut slot = self.lock()?;
        slot.authorize(owner)?;
        if slot.state.current(generation) {
            slot.state.activity = Some(Instant::now())
        }
        Ok(slot.state)
    }

    pub fn mark_lost(
        &self,
        owner: Option<&Owner>,
        generation: u64,
        reason: Reason,
    ) -> Result<State, Error> {
        let mut slot = self.lock()?;
        slot.authorize(owner)?;
        if slot.state.current(generation) {
            slot.state.end(Phase::Disconnected, reason)
        }
        Ok(slot.state)
    }

    /// None closes immediately. A grace period half-closes the socket and
    /// reports whether EOF was actually observed before the deadline.
    pub fn release(
        &self,
        owner: Option<&Owner>,
        reason: Reason,
        grace: Option<Duration>,
    ) -> Result<Option<Drain>, Error> {
        if grace.is_some_and(|d| d.is_zero() || d > Duration::from_secs(60)) {
            return Err(Error::InvalidConfig);
        }
        let mut slot = self.lock()?;
        slot.authorize(owner)?;
        let report = slot
            .session
            .take()
            .and_then(|mut session| grace.map(|d| session.drain(d)));
        slot.state.end(Phase::Disconnected, reason);
        Ok(report)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn policy_bounds() {
        for policy in [
            Policy {
                attempts: 0,
                ..Policy::default()
            },
            Policy {
                multiplier: 0,
                ..Policy::default()
            },
            Policy {
                cap: Duration::ZERO,
                ..Policy::default()
            },
            Policy {
                timeout: Duration::ZERO,
                ..Policy::default()
            },
        ] {
            assert!(matches!(
                Supervisor::new(1, policy),
                Err(Error::InvalidConfig)
            ));
        }
    }
}
