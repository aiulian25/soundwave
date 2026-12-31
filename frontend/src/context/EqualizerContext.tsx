/**
 * Equalizer Context - Manages Web Audio API equalizer nodes
 * 
 * Provides:
 * - 10-band parametric EQ
 * - Built-in presets (Flat, Rock, Pop, Classical, Jazz, etc.)
 * - Custom user presets with persistence
 * - Bass boost and other effects
 */

import React, { createContext, useContext, useCallback, useMemo, useRef, useEffect } from 'react';
import { useSettings } from './SettingsContext';
import { dataOwner, pendingLogout } from '../utils/accountData';
import { BUILTIN_PRESETS, EQ_FREQUENCIES, MIN_GAIN, MAX_GAIN, type EQPreset } from '../config/equalizer';

export { BUILTIN_PRESETS, EQ_FREQUENCIES, EQ_LABELS, MIN_GAIN, MAX_GAIN, type EQPreset } from '../config/equalizer';

interface EqualizerState {
  enabled: boolean;
  activePresetId: string;
  gains: number[];
  customPresets: EQPreset[];
}

interface EqualizerContextValue {
  // State
  enabled: boolean;
  activePresetId: string;
  gains: number[];
  presets: EQPreset[]; // Built-in + custom
  customPresets: EQPreset[];
  
  // Actions
  setEnabled: (enabled: boolean) => void;
  setGain: (bandIndex: number, gain: number) => void;
  setGains: (gains: number[]) => void;
  selectPreset: (presetId: string) => void;
  saveCustomPreset: (name: string) => void;
  deleteCustomPreset: (presetId: string) => void;
  resetToFlat: () => void;
  
  // Audio node connection
  connectAudioSource: (source: AudioNode, destination: AudioNode, context: AudioContext) => void;
  disconnectAudio: () => void;
}

const EqualizerContext = createContext<EqualizerContextValue | null>(null);

const NO_CUSTOM_PRESETS: EQPreset[] = [];

export function EqualizerProvider({ children }: { children: React.ReactNode }) {
  const { confirmedSettings, getExtraSetting, updateExtraSetting } = useSettings();
  // Settings already apply edits optimistically and replace them on confirmation or rollback.
  // Keeping another copy here would retain presets across sign-ins and config replacements.
  const owner = confirmedSettings?.owner;
  const saved: EqualizerState | null = owner && owner === dataOwner() && !pendingLogout()
    ? getExtraSetting('equalizer', null)
    : null;
  const enabled = saved?.enabled ?? true;
  const activePresetId = saved?.activePresetId || 'flat';
  const gains = saved?.gains ?? BUILTIN_PRESETS[0].gains;
  const customPresets = saved?.customPresets ?? NO_CUSTOM_PRESETS;

  // Audio nodes
  const filtersRef = useRef<BiquadFilterNode[]>([]);
  const audioContextRef = useRef<AudioContext | null>(null);
  const sourceNodeRef = useRef<AudioNode | null>(null);
  const destinationNodeRef = useRef<AudioNode | null>(null);
  const isConnectedRef = useRef(false);
  
  // All presets (built-in + custom)
  const allPresets = useMemo(() => [...BUILTIN_PRESETS, ...customPresets], [customPresets]);
  
  // Save state to settings
  const saveState = useCallback(async (state: Partial<EqualizerState>) => {
    const currentState: EqualizerState = {
      enabled,
      activePresetId,
      gains,
      customPresets,
      ...state,
    };
    await updateExtraSetting('equalizer', currentState);
  }, [enabled, activePresetId, gains, customPresets, updateExtraSetting]);
  
  // Apply gains to filter nodes
  const applyGains = useCallback((newGains: number[]) => {
    filtersRef.current.forEach((filter, index) => {
      if (filter && newGains[index] !== undefined) {
        filter.gain.value = enabled ? newGains[index] : 0;
      }
    });
  }, [enabled]);
  
  // Create filter nodes
  const createFilters = useCallback((context: AudioContext) => {
    // Clean up existing filters
    filtersRef.current = [];
    
    // Create 10 peaking filters for each frequency band
    EQ_FREQUENCIES.forEach((freq, index) => {
      const filter = context.createBiquadFilter();
      filter.type = 'peaking';
      filter.frequency.value = freq;
      filter.Q.value = 1.4; // Standard Q for 10-band EQ
      filter.gain.value = enabled ? gains[index] : 0;
      filtersRef.current.push(filter);
    });
    
    // Connect filters in series
    for (let i = 0; i < filtersRef.current.length - 1; i++) {
      filtersRef.current[i].connect(filtersRef.current[i + 1]);
    }
    
    return {
      input: filtersRef.current[0],
      output: filtersRef.current[filtersRef.current.length - 1],
    };
  }, [enabled, gains]);
  
  // Connect audio source through EQ
  const connectAudioSource = useCallback((
    source: AudioNode,
    destination: AudioNode,
    context: AudioContext
  ) => {
    // Store references
    audioContextRef.current = context;
    sourceNodeRef.current = source;
    destinationNodeRef.current = destination;
    
    // Create filters if needed
    if (filtersRef.current.length === 0) {
      createFilters(context);
    }
    
    // Connect: source -> EQ filters -> destination
    if (filtersRef.current.length > 0) {
      source.connect(filtersRef.current[0]);
      filtersRef.current[filtersRef.current.length - 1].connect(destination);
      isConnectedRef.current = true;
      console.log('[EQ] Connected audio source through equalizer');
    }
  }, [createFilters]);
  
  // Disconnect audio
  const disconnectAudio = useCallback(() => {
    if (isConnectedRef.current && sourceNodeRef.current && filtersRef.current.length > 0) {
      try {
        sourceNodeRef.current.disconnect();
        filtersRef.current.forEach(filter => filter.disconnect());
      } catch (e) {
        // Ignore disconnect errors
      }
      isConnectedRef.current = false;
    }
  }, []);
  
  // Toggle enabled
  const setEnabled = useCallback((newEnabled: boolean) => {
    saveState({ enabled: newEnabled });
  }, [saveState]);
  
  // Set single band gain
  const setGain = useCallback((bandIndex: number, gain: number) => {
    const newGains = [...gains];
    newGains[bandIndex] = Math.max(MIN_GAIN, Math.min(MAX_GAIN, gain));
    saveState({ gains: newGains, activePresetId: 'custom' });
  }, [gains, saveState]);
  
  // Set all gains
  const setGains = useCallback((newGains: number[]) => {
    const clampedGains = newGains.map(g => Math.max(MIN_GAIN, Math.min(MAX_GAIN, g)));
    saveState({ gains: clampedGains });
  }, [saveState]);
  
  // Select preset
  const selectPreset = useCallback((presetId: string) => {
    const preset = allPresets.find(p => p.id === presetId);
    if (preset) {
      saveState({ activePresetId: presetId, gains: preset.gains });
    }
  }, [allPresets, saveState]);
  
  // Save custom preset
  const saveCustomPreset = useCallback((name: string) => {
    const id = `custom-${Date.now()}`;
    const newPreset: EQPreset = {
      id,
      name,
      gains: [...gains],
      isCustom: true,
    };
    const newCustomPresets = [...customPresets, newPreset];
    saveState({ customPresets: newCustomPresets, activePresetId: id });
  }, [gains, customPresets, saveState]);
  
  // Delete custom preset
  const deleteCustomPreset = useCallback((presetId: string) => {
    const newCustomPresets = customPresets.filter(p => p.id !== presetId);
    saveState({ 
      customPresets: newCustomPresets, 
      activePresetId: activePresetId === presetId ? 'flat' : activePresetId,
      gains: activePresetId === presetId ? Array(10).fill(0) : gains,
    });
  }, [customPresets, activePresetId, gains, saveState]);
  
  // Reset to flat
  const resetToFlat = useCallback(() => {
    selectPreset('flat');
  }, [selectPreset]);
  
  useEffect(() => {
    applyGains(gains);
  }, [gains, applyGains]);
  
  return (
    <EqualizerContext.Provider
      value={{
        enabled,
        activePresetId,
        gains,
        presets: allPresets,
        customPresets,
        setEnabled,
        setGain,
        setGains,
        selectPreset,
        saveCustomPreset,
        deleteCustomPreset,
        resetToFlat,
        connectAudioSource,
        disconnectAudio,
      }}
    >
      {children}
    </EqualizerContext.Provider>
  );
}

export function useEqualizer() {
  const context = useContext(EqualizerContext);
  if (!context) {
    throw new Error('useEqualizer must be used within EqualizerProvider');
  }
  return context;
}
