
import { useEffect, useState, useCallback, useRef } from 'react';
import { AppState, PermissionsAndroid, Platform } from 'react-native';
import Geolocation from '@react-native-community/geolocation';

const CONFIG = {
  skipPermissionRequests: true,
  authorizationLevel: 'whenInUse',
  locationProvider: 'playServices',
};

Geolocation.setRNConfiguration(CONFIG);

async function requestLocationPermission() {
  if (Platform.OS !== 'android') return true;

  const fine = PermissionsAndroid.PERMISSIONS.ACCESS_FINE_LOCATION;
  const coarse = PermissionsAndroid.PERMISSIONS.ACCESS_COARSE_LOCATION;

  if (await PermissionsAndroid.check(fine)) {
    return true;
  }

  const result = await PermissionsAndroid.requestMultiple([
    fine,
    coarse,
  ]);

  return (
    result[fine] === PermissionsAndroid.RESULTS.GRANTED ||
    result[coarse] === PermissionsAndroid.RESULTS.GRANTED
  );
}

export function useLocation() {
  const [coords, setCoords] = useState(null);
  const [status, setStatus] = useState('loading');
  const [debug, setDebug] = useState('Starting location service...');
  const latestFix = useRef(0);

  const feed = useCallback((lat, lon, timestamp = Date.now()) => {
    if (
      !Number.isFinite(lat) ||
      !Number.isFinite(lon) ||
      Math.abs(lat) > 90 ||
      Math.abs(lon) > 180 ||
      timestamp < latestFix.current
    ) {
      return;
    }

    latestFix.current = timestamp;
    setCoords({ lat, lon });
    setStatus('ok');
  }, []);

  const note = useCallback((msg) => {
    setDebug(String(msg));
  }, []);

  useEffect(() => {
    let alive = true;
    let haveFix = false;
    let watchId = null;
    let retryTimer = null;
    let generation = 0;
    let starting = false;

    function stop() {
      generation += 1;

      if (retryTimer !== null) {
        clearTimeout(retryTimer);
        retryTimer = null;
      }

      if (watchId !== null) {
        Geolocation.clearWatch(watchId);
        watchId = null;
      }
    }

    function validRun(run) {
      return alive && generation === run;
    }

    function got(position, run) {
      if (!validRun(run)) return;

      const lat = position?.coords?.latitude;
      const lon = position?.coords?.longitude;

      if (
        !Number.isFinite(lat) ||
        !Number.isFinite(lon) ||
        Math.abs(lat) > 90 ||
        Math.abs(lon) > 180
      ) {
        return;
      }

      haveFix = true;

      feed(lat, lon, position.timestamp || Date.now());

      setDebug(
        `Location received. Accuracy: ${
          position.coords.accuracy ?? 'unknown'
        } metres`
      );

      if (retryTimer !== null) {
        clearTimeout(retryTimer);
        retryTimer = null;
      }
    }

    function reportError(error, source, run) {
      if (!validRun(run)) return;

      const message =
        `${source}: code ${error?.code ?? 'unknown'} ` +
        `${error?.message ?? ''}`;

      setDebug(message);
      console.warn('[MatchWay Location]', message);
    }

    function startWatcher(run, precise) {
      if (!validRun(run) || watchId !== null) return;

      watchId = Geolocation.watchPosition(
        (position) => got(position, run),
        (error) => {
          if (!validRun(run)) return;

          reportError(error, 'Location watcher', run);

          if (error?.code === 1) {
            stop();
            setCoords(null);
            setStatus('denied');
          }
        },
        {
          enableHighAccuracy: precise,
          distanceFilter: 5,
          interval: 5000,
          fastestInterval: 3000,
          timeout: 30000,
          maximumAge: 10000,
        }
      );
    }

    function acquire(run, precise, attempt = 1) {
      if (!validRun(run) || haveFix) return;

      setDebug(`Finding location, attempt ${attempt}...`);

      Geolocation.getCurrentPosition(
        (position) => {
          if (!validRun(run)) return;

          got(position, run);
          startWatcher(run, precise);
        },
        (error) => {
          if (!validRun(run)) return;

          reportError(error, `Attempt ${attempt}`, run);

          if (error?.code === 1) {
            stop();
            setCoords(null);
            setStatus('denied');
            return;
          }

          startWatcher(run, precise);

          if (!haveFix) {
            setStatus(attempt >= 2 ? 'error' : 'loading');

            retryTimer = setTimeout(() => {
              acquire(run, precise, attempt + 1);
            }, 5000);
          }
        },
        {
          enableHighAccuracy: precise && attempt > 1,
          timeout: 30000,
          maximumAge: attempt === 1 ? 30000 : 0,
        }
      );
    }

    async function start() {
      if (!alive || starting) return;

      starting = true;
      stop();

      const run = generation;
      haveFix = false;

      setStatus('loading');
      setCoords(null);
      setDebug('Checking location permission...');

      try {
        const granted = await requestLocationPermission();

        if (!validRun(run)) return;

        if (!granted) {
          setStatus('denied');
          setDebug('Location permission denied');
          return;
        }

        const precise =
          Platform.OS !== 'android' ||
          await PermissionsAndroid.check(
            PermissionsAndroid.PERMISSIONS.ACCESS_FINE_LOCATION
          );

        if (!validRun(run)) return;

        acquire(run, precise);
      } catch (error) {
        if (!validRun(run)) return;

        reportError(error, 'Location initialization', run);
        setStatus('error');
      } finally {
        starting = false;
      }
    }

    start();

    let previousState = AppState.currentState;

    const subscription = AppState.addEventListener(
      'change',
      (nextState) => {
        if (
          nextState === 'active' &&
          previousState !== 'active'
        ) {
          start();
        }

        previousState = nextState;
      }
    );

    return () => {
      alive = false;
      stop();
      subscription.remove();
    };
  }, [feed]);

  return {
    coords,
    status,
    debug,
    feed,
    note,
  };
}
