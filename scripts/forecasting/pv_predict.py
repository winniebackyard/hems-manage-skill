import argparse
import os
import glob
import pandas as pd
import numpy as np

os.environ["CUDA_VISIBLE_DEVICES"] = "-1"
# Force CPU-only execution. Must be set before importing TensorFlow.

import tensorflow as tf
from tensorflow.keras.models import Model
from tensorflow.keras.layers import Input, LSTM, Bidirectional, Dense, Dropout, Conv1D, MaxPooling1D, GlobalMaxPooling1D, MultiHeadAttention, LayerNormalization, Concatenate, Flatten, Add, Multiply
from tensorflow.keras.optimizers import Adam
from tensorflow.keras.callbacks import EarlyStopping, ReduceLROnPlateau
from sklearn.preprocessing import StandardScaler, MinMaxScaler
from sklearn.metrics import mean_absolute_error
import matplotlib
import joblib
matplotlib.use('Agg') 
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
import warnings

from pv_baseline import (
    apply_postprocessing,
    baseline_scale_factor,
    day_ago_baseline,
    history_scale,
    irradiance_gate,
    potential_envelope_baseline,
    robust_srad_ratio_baseline,
)

warnings.filterwarnings('ignore')

PV_COL_CANDIDATES = ['pv_total_power', 'target', 'e_load_total']
SRAD_COL_CANDIDATES = ['srad', 'solar_radiation']

try:
    # Extra guard: hide all GPUs even if CUDA runtime exists.
    tf.config.set_visible_devices([], 'GPU')
except Exception:
    pass


class HyperparameterConfig:
    def __init__(self):
        self.sequence_length = 24 * 7  # History window: past 7 days (168 hours)
        self.prediction_length = 24    # 棰勬祴鏃堕棿姝ワ紝24灏忔椂
        
        # 妯″瀷鍙傛暟
        self.lstm_units = 64
        self.attention_heads = 4
        self.cnn_filters = 64
        self.cnn_kernel_size = 3
        self.dropout_rate = 0.3
        self.l2_regularization = 0.001
        
        # 璁粌鍙傛暟
        self.learning_rate = 0.001
        self.batch_size = 32
        self.epochs = 200
        self.early_stopping_patience = 30
        self.early_stopping_min_delta = 1e-4
        self.early_stopping_monitor = "val_loss"
        self.reduce_lr_patience = 10
        # 鐗╃悊鏉冮噸鍙傛暟
        self.peak_weight = 25.0  
        self.peak_threshold_multiplier = 0.5 
        self.normal_weight = 1.0
        self.huber_delta = 1.0
        
        # 鏁版嵁闆嗗垝鍒?
        self.train_ratio = 0.8
        self.val_ratio = 0.1
        self.test_ratio = 0.1
        # Memory safety: cap total generated samples. Use 0 or negative for no limit.
        self.max_samples = 150000
        # Baseline control: downscale day-ago baseline by future-vs-history srad ratio.
        # This reduces over-prediction when the next day has much lower irradiance.
        self.use_srad_gated_baseline = True
        self.baseline_gate_min = 0.0
        self.baseline_gate_max = 2.0
        self.baseline_gate_power = 1.0
        self.baseline_gate_eps = 1e-3
        # Baseline strategy:
        # potential_envelope: estimate 7-day potential upper envelope then apply
        # hour-wise availability to get stable expected output.
        self.baseline_mode = "potential_envelope"  # choices: dayago / robust_srad_ratio / potential_envelope
        self.baseline_days = 7
        self.baseline_ratio_quantile = 0.8
        self.baseline_min_ratio_samples = 2
        self.baseline_min_srad = 20.0
        self.baseline_ratio_clip_max = 5.0
        self.baseline_ratio_eps = 1e-3
        # Potential-envelope baseline parameters.
        self.potential_cap_quantile = 0.98
        self.potential_ratio_quantile = 0.90
        self.potential_avail_quantile = 0.70
        self.potential_day_min_srad = 50.0
        self.potential_ratio_min_srad = 200.0
        self.potential_avail_min = 0.75
        self.potential_avail_max = 1.05
        self.potential_avail_shrink_k = 12.0
        self.potential_temp_beta = 0.0
        self.potential_temp_clip_min = 0.7
        self.potential_temp_clip_max = 1.1
        self.potential_cap_margin = 1.05
        self.potential_eps = 1e-3
        # History/device scale for weather main branch:
        # scale ~= robust median(pv/srad) on high-irradiance history points.
        self.use_history_scale = True
        self.scale_min_srad = 200.0
        self.scale_min_points = 3
        self.scale_winsor_low = 0.05
        self.scale_winsor_high = 0.95
        self.scale_fallback_quantile = 0.90
        self.scale_ema_alpha = 0.20
        self.scale_clip_min = 0.05
        self.scale_clip_max = 20.0
        self.scale_eps = 1e-3
        # Mild history-scale correction on baseline:
        # baseline_eff = baseline_raw * clip((scale/scale_ref)^alpha, min, max)
        self.use_history_scaled_baseline = True
        self.baseline_scale_alpha = 0.5
        self.baseline_scale_min = 0.85
        self.baseline_scale_max = 1.15
        self.baseline_scale_eps = 1e-3
        # Conservative potential-anchor uplift (applied post prediction).
        self.use_potential_anchor = False
        self.potential_min_srad = 200.0
        self.potential_quantile = 0.80
        self.potential_min_points = 24
        self.potential_shrink_k = 48.0
        self.potential_quality_high_threshold = 0.70
        self.potential_gate = 0.30
        self.potential_margin = 0.0
        self.potential_uplift_cap = 0.30
        # Ramp-rate constraint for prediction stability.
        self.use_ramp_constraint = True
        self.ramp_quantile = 0.90
        self.ramp_min = 5.0
        self.ramp_shrink_k = 48.0

def pick_col(df, candidates):
    for c in candidates:
        if c in df.columns:
            return c
    return None


def is_all_zero_series(series, atol=1e-9):
    s = pd.to_numeric(series, errors='coerce').dropna()
    if s.empty:
        return True
    return bool(np.isclose(s.to_numpy(dtype=float), 0.0, atol=atol).all())


def corr_or_nan(df, x_col, y_col):
    if len(df) < 2:
        return np.nan
    sub = df[[x_col, y_col]].copy()
    sub[x_col] = pd.to_numeric(sub[x_col], errors='coerce')
    sub[y_col] = pd.to_numeric(sub[y_col], errors='coerce')
    sub = sub.dropna(subset=[x_col, y_col])
    if len(sub) < 2:
        return np.nan
    x = sub[x_col].to_numpy(dtype=float)
    y = sub[y_col].to_numpy(dtype=float)
    if np.nanstd(x) == 0 or np.nanstd(y) == 0:
        return np.nan
    return float(sub[x_col].corr(sub[y_col], method='pearson'))


def clean_and_select_file(df, corr_threshold=0.4):
    """
    Keep rules aligned with check_pv_srad_mismatch.py:
    1) Remove rows where srad < 0
    2) Drop whole file if PV is all zero
    3) Keep file only if |pearson_day(srad, pv)| > corr_threshold
    """
    srad_col = pick_col(df, SRAD_COL_CANDIDATES)
    pv_col = pick_col(df, PV_COL_CANDIDATES)
    if srad_col is None or pv_col is None:
        return None, {
            'status': 'missing_required_columns',
            'srad_col': srad_col,
            'pv_col': pv_col,
            'neg_rows_removed': 0,
            'pearson_day': np.nan,
            'rows_day': 0,
        }

    part = df.copy()
    srad_num = pd.to_numeric(part[srad_col], errors='coerce')
    neg_mask = srad_num < 0
    neg_rows = int(neg_mask.fillna(False).sum())
    if neg_rows > 0:
        part = part.loc[~neg_mask.fillna(False)].copy()

    if len(part) == 0:
        return None, {
            'status': 'dropped_empty_after_negative_srad_drop',
            'srad_col': srad_col,
            'pv_col': pv_col,
            'neg_rows_removed': neg_rows,
            'pearson_day': np.nan,
            'rows_day': 0,
        }

    if is_all_zero_series(part[pv_col]):
        return None, {
            'status': 'dropped_file_pv_all_zero',
            'srad_col': srad_col,
            'pv_col': pv_col,
            'neg_rows_removed': neg_rows,
            'pearson_day': np.nan,
            'rows_day': 0,
        }

    eval_df = pd.DataFrame(
        {
            'srad': pd.to_numeric(part[srad_col], errors='coerce'),
            'pv': pd.to_numeric(part[pv_col], errors='coerce'),
        }
    ).dropna(subset=['srad', 'pv'])
    day_df = eval_df.loc[eval_df['srad'] > 0].copy()
    pearson_day = corr_or_nan(day_df, 'srad', 'pv')
    rows_day = int(len(day_df))

    if np.isnan(pearson_day) or abs(pearson_day) <= corr_threshold:
        return None, {
            'status': 'dropped_by_corr_threshold',
            'srad_col': srad_col,
            'pv_col': pv_col,
            'neg_rows_removed': neg_rows,
            'pearson_day': pearson_day,
            'rows_day': rows_day,
        }

    return part, {
        'status': 'kept',
        'srad_col': srad_col,
        'pv_col': pv_col,
        'neg_rows_removed': neg_rows,
        'pearson_day': pearson_day,
        'rows_day': rows_day,
    }

class PVPowerTrainer:
    def __init__(self, config=None, output_dir="."):
        self.config = config if config is not None else HyperparameterConfig()
        self.scaler_x = StandardScaler() 
        self.scaler_y = MinMaxScaler(feature_range=(0, 1))
        self.scaler_f = StandardScaler()
        self.output_dir = output_dir
        os.makedirs(self.output_dir, exist_ok=True)
        
        self.future_cols = ['solar_radiation', 'temp_mean', 'humidity', 'hour_sin', 'hour_cos']
        self.actual_hist_cols = [] # 鐢ㄤ簬璁板綍瀹為檯鐢ㄥ埌鐨勫巻鍙茬壒寰?

    def _compute_scale_raw(self, hist_target, hist_srad):
        """Robust per-window scale from historical pv/srad."""
        return history_scale(hist_target, hist_srad, self.config)

    def _compute_baseline_scale_factor(self, x_scale, scale_ref):
        """Mild baseline correction factor from history scale."""
        return baseline_scale_factor(x_scale, scale_ref, self.config)

    def _compute_potential_baseline_from_history(
        self,
        hist_pv,
        hist_srad,
        hist_hour,
        fut_srad,
        fut_hour,
        hist_temp=None,
        fut_temp=None,
    ):
        return potential_envelope_baseline(
            hist_pv,
            hist_srad,
            hist_hour,
            fut_srad,
            fut_hour,
            self.config,
            hist_temp=hist_temp,
            fut_temp=fut_temp,
        )

    def _build_device_quality_and_potential(self, df):
        sid_col = '__source_file' if '__source_file' in df.columns else None
        if sid_col is None:
            return {}, {}, 0.0

        work = df[[sid_col, 'target', 'solar_radiation']].copy()
        work['target'] = pd.to_numeric(work['target'], errors='coerce')
        work['solar_radiation'] = pd.to_numeric(work['solar_radiation'], errors='coerce')
        work = work.dropna(subset=['target', 'solar_radiation'])
        if len(work) == 0:
            return {}, {}, 0.0

        eps = 1e-6
        min_srad = float(getattr(self.config, 'potential_min_srad', 200.0))
        q = float(getattr(self.config, 'potential_quantile', 0.8))
        min_points = int(getattr(self.config, 'potential_min_points', 24))
        shrink_k = float(getattr(self.config, 'potential_shrink_k', 48.0))

        all_mask = (work['solar_radiation'] > min_srad) & (work['target'] >= 0)
        all_ratio = (work.loc[all_mask, 'target'] / np.maximum(work.loc[all_mask, 'solar_radiation'], eps)).to_numpy(dtype=float)
        all_ratio = all_ratio[np.isfinite(all_ratio)]
        global_potential = float(np.nanquantile(all_ratio, q)) if len(all_ratio) > 0 else 0.0

        potential_map = {}
        quality_map = {}
        for sid, g in work.groupby(sid_col):
            day = g.loc[g['solar_radiation'] > 0, ['solar_radiation', 'target']].dropna()
            if len(day) >= 2 and day['solar_radiation'].std() > 0 and day['target'].std() > 0:
                quality_map[str(sid)] = float(day['solar_radiation'].corr(day['target'], method='pearson'))
            else:
                quality_map[str(sid)] = np.nan

            gm = g.loc[(g['solar_radiation'] > min_srad) & (g['target'] >= 0)]
            ratio = (gm['target'] / np.maximum(gm['solar_radiation'], eps)).to_numpy(dtype=float)
            ratio = ratio[np.isfinite(ratio)]
            if len(ratio) >= min_points:
                local_potential = float(np.nanquantile(ratio, q))
            elif len(ratio) > 0:
                local_potential = float(np.nanmedian(ratio))
            else:
                local_potential = global_potential

            w = len(ratio) / (len(ratio) + shrink_k) if len(ratio) > 0 else 0.0
            potential_map[str(sid)] = float(w * local_potential + (1.0 - w) * global_potential)

        return potential_map, quality_map, global_potential

    def _build_device_ramp_limits(self, df):
        sid_col = '__source_file' if '__source_file' in df.columns else None
        if sid_col is None:
            return {}, float(getattr(self.config, 'ramp_min', 5.0))

        work = df[[sid_col, 'datetime', 'target']].copy()
        work['target'] = pd.to_numeric(work['target'], errors='coerce')
        work = work.dropna(subset=['datetime', 'target'])
        if len(work) == 0:
            return {}, float(getattr(self.config, 'ramp_min', 5.0))

        q = float(getattr(self.config, 'ramp_quantile', 0.9))
        ramp_min = float(getattr(self.config, 'ramp_min', 5.0))
        shrink_k = float(getattr(self.config, 'ramp_shrink_k', 48.0))

        diffs_all = []
        for _, g in work.groupby(sid_col):
            gg = g.sort_values('datetime')
            d = np.abs(np.diff(gg['target'].to_numpy(dtype=float)))
            d = d[np.isfinite(d)]
            if len(d) > 0:
                diffs_all.append(d)
        if diffs_all:
            diffs = np.concatenate(diffs_all)
            global_ramp = float(max(ramp_min, np.nanquantile(diffs, q)))
        else:
            global_ramp = ramp_min

        ramp_map = {}
        for sid, g in work.groupby(sid_col):
            gg = g.sort_values('datetime')
            d = np.abs(np.diff(gg['target'].to_numpy(dtype=float)))
            d = d[np.isfinite(d)]
            if len(d) > 0:
                local = float(max(ramp_min, np.nanquantile(d, q)))
                w = len(d) / (len(d) + shrink_k)
                ramp_map[str(sid)] = float(w * local + (1.0 - w) * global_ramp)
            else:
                ramp_map[str(sid)] = global_ramp

        return ramp_map, global_ramp

    def _apply_anchor_and_ramp(
        self,
        preds_real,
        src_ids,
        sr_future,
        hist_last,
        potential_map,
        quality_map,
        global_potential,
        ramp_map,
        global_ramp,
    ):
        return apply_postprocessing(
            preds_real,
            src_ids,
            sr_future,
            hist_last,
            self.config,
            potential_map=potential_map,
            quality_map=quality_map,
            global_potential=global_potential,
            ramp_map=ramp_map,
            global_ramp=global_ramp,
        )

    def _build_history_encoder(self, input_layer):
        x = Conv1D(filters=self.config.cnn_filters, kernel_size=self.config.cnn_kernel_size, padding='same', activation='relu')(input_layer)
        x = MaxPooling1D(pool_size=2)(x)
        x = Bidirectional(LSTM(self.config.lstm_units, return_sequences=True, kernel_regularizer=tf.keras.regularizers.l2(self.config.l2_regularization)))(x)
        attn = MultiHeadAttention(num_heads=self.config.attention_heads, key_dim=self.config.lstm_units)(x, x)
        x = LayerNormalization()(attn)
        vector = GlobalMaxPooling1D()(x)
        vector = Dropout(self.config.dropout_rate)(vector)
        return vector

    def build_model(self, hist_shape, future_shape):
        input_past = Input(shape=hist_shape, name='input_past')
        past_vector = self._build_history_encoder(input_past)
        
        input_future = Input(shape=future_shape, name='input_future')
        input_scale = Input(shape=(1,), name='input_scale')
        # Weather-driven main path.
        weather_vector = Flatten()(input_future)
        weather_vector = Dense(128, activation='relu', name='weather_dense_1')(weather_vector)
        weather_vector = Dense(64, activation='relu', name='weather_dense_2')(weather_vector)
        weather_main = Dense(self.config.prediction_length, activation='linear', name='weather_main')(weather_vector)
        scale_expand = Dense(
            self.config.prediction_length,
            activation='linear',
            use_bias=False,
            trainable=False,
            kernel_initializer=tf.keras.initializers.Ones(),
            name='scale_expand'
        )(input_scale)
        weather_scaled = Multiply(name='weather_scaled')([weather_main, scale_expand])

        # History-as-reference path.
        hist_ref = Dense(64, activation='relu', name='hist_ref_dense')(past_vector)
        ref_combined = Concatenate(name='ref_concat')([hist_ref, weather_vector])
        ref_combined = Dense(128, activation='relu', name='ref_dense_1')(ref_combined)
        ref_combined = Dropout(0.2, name='ref_dropout')(ref_combined)
        hist_delta = Dense(self.config.prediction_length, activation='tanh', name='hist_delta')(ref_combined)

        # Context gate controls how much history correction is trusted.
        gate_input = Concatenate(name='gate_concat')([past_vector, weather_vector])
        gate = Dense(self.config.prediction_length, activation='sigmoid', name='history_gate')(gate_input)
        gated_delta = Multiply(name='gated_hist_delta')([hist_delta, gate])
        outputs = Add(name='final_output')([weather_scaled, gated_delta])
        
        model = Model(inputs=[input_past, input_future, input_scale], outputs=outputs)

        # Residual target training is applied in train_and_evaluate.
        model.compile(optimizer=Adam(learning_rate=self.config.learning_rate), loss='mae', metrics=['mae'])
        return model

    def process_data(self, df):
        df = df.copy()
         
        # 鍩虹娓呮礂
        if 'solar_radiation' in df.columns:
            abnormal_mask = df['solar_radiation'] < 0
            n_abnormal = int(abnormal_mask.sum())
            if n_abnormal > 0:
                print(f"[DataCleaning] Found {n_abnormal} rows with solar_radiation < 0. Dropping these rows.")
                df = df.loc[~abnormal_mask].reset_index(drop=True)

        df['hour'] = df['datetime'].dt.hour
        df['month'] = df['datetime'].dt.month
        df['hour_sin'] = np.sin(2 * np.pi * df['hour'] / 24)
        df['hour_cos'] = np.cos(2 * np.pi * df['hour'] / 24)
        
        if 'tmax' in df.columns and 'tmin' in df.columns:
            df['temp_mean'] = (df['tmax'] + df['tmin']) / 2
        
        # 先向前填充(ffill)，再向后填充(bfill)，最后剩余的空值用0填充
        df = df.ffill().bfill().fillna(0)
        
        # ========================================================
        # 銆愮壒寰侀€夋嫨鎺у埗鍙般€?
        # ========================================================
        # Keep target out of the blacklist so historical output is included
        # in the past input window (no leakage because labels are future steps).
        blacklist = ['datetime', '__source_file', 'device_sn', 'tmax', 'tmin', 'precipitation']
        
        hist_cols = [c for c in df.columns if c not in blacklist]
        
        # 璁板綍涓嬫潵渚涚粯鍥句娇鐢?
        self.actual_hist_cols = hist_cols
        
        fut_cols = [c for c in self.future_cols if c in df.columns]
        
        print(f"Final History Features Used: {hist_cols}")
        print(f"Final Future Features Used: {fut_cols}")
        
        return df, hist_cols, fut_cols

    def create_dataset(self, df, hist_cols, fut_cols):
        # Keep arrays in float32 to reduce memory footprint.
        data_x = self.scaler_x.fit_transform(df[hist_cols].values).astype(np.float32)
        data_f = self.scaler_f.fit_transform(df[fut_cols].values).astype(np.float32)
        data_y = self.scaler_y.fit_transform(df['target'].values.reshape(-1, 1)).flatten().astype(np.float32)
        target_raw = pd.to_numeric(df['target'], errors='coerce').to_numpy(dtype=np.float32)
        hist_raw = df[hist_cols].values.astype(np.float32)
        target_hist_idx = hist_cols.index('target') if 'target' in hist_cols else None
        srad_hist_idx = hist_cols.index('solar_radiation') if 'solar_radiation' in hist_cols else None
        timestamps = pd.to_datetime(df['datetime']).reset_index(drop=True)
        if '__source_file' in df.columns:
            series_ids = df['__source_file'].fillna('__unknown__').astype(str).values
        else:
            series_ids = np.array(['__single__'] * len(df))
        fut_raw = df[fut_cols].values.astype(np.float32) if len(fut_cols) > 0 else None
        srad_idx = fut_cols.index('solar_radiation') if 'solar_radiation' in fut_cols else None
        y_scale = float(self.scaler_y.scale_[0])
        y_min = float(self.scaler_y.min_[0])

        baseline_mode = str(getattr(self.config, 'baseline_mode', 'dayago')).lower()
        use_robust_baseline = baseline_mode == 'robust_srad_ratio'
        use_potential_baseline = baseline_mode == 'potential_envelope'
        temp_idx = fut_cols.index('temp_mean') if 'temp_mean' in fut_cols else None
        
        X_hist, X_fut, X_scale, Y_abs, Y_baseline, Y_base_gate, night_mask, T = [], [], [], [], [], [], [], []
        SRC, SR_FUT, HIST_LAST = [], [], []
        seq_len = self.config.sequence_length
        pred_len = self.config.prediction_length
        total_len = len(df)
        req_len = seq_len + pred_len
        
        if total_len <= req_len:
            return None, None, None, None, None, None, None, None, None, None, None

        total_segments = 0
        usable_segments = 0
        series_count = 0

        max_samples = int(getattr(self.config, 'max_samples', 0))
        stop_early = False

        for sid in np.unique(series_ids):
            sid_idx = np.where(series_ids == sid)[0]
            if len(sid_idx) <= req_len:
                continue

            series_count += 1
            sid_times = pd.Series(timestamps.iloc[sid_idx].values)
            sid_diffs = sid_times.diff()
            sid_valid_diffs = sid_diffs.dropna()
            if sid_valid_diffs.empty:
                continue

            expected_step = sid_valid_diffs.mode().iloc[0]
            if pd.isna(expected_step) or expected_step <= pd.Timedelta(0):
                continue
            sid_continuity = sid_diffs.eq(expected_step)
            sid_segment_ids = (~sid_continuity).cumsum().values
            total_segments += int(pd.Series(sid_segment_ids).nunique())

            for seg_id in np.unique(sid_segment_ids):
                local_pos = np.where(sid_segment_ids == seg_id)[0]
                idx = sid_idx[local_pos]
                seg_len = len(idx)
                if seg_len <= req_len:
                    continue

                usable_segments += 1
                seg_x = data_x[idx]
                seg_f = data_f[idx]
                seg_y = data_y[idx]
                seg_hist_raw = hist_raw[idx]
                seg_y_raw = target_raw[idx]
                seg_t = timestamps.iloc[idx].values
                seg_hour = pd.DatetimeIndex(seg_t).hour.to_numpy()
                seg_f_raw = fut_raw[idx] if fut_raw is not None else None
                prev_scale = None

                for i in range(seg_len - req_len):
                    if max_samples > 0 and len(X_hist) >= max_samples:
                        stop_early = True
                        break

                    hist_start = i
                    fut_start = i + seq_len
                    fut_end = fut_start + pred_len

                    X_hist.append(seg_x[hist_start : hist_start + seq_len])
                    X_fut.append(seg_f[fut_start : fut_end])

                    # Robust history/device scale from the past history window.
                    if (
                        self.config.use_history_scale
                        and target_hist_idx is not None
                        and srad_hist_idx is not None
                    ):
                        hist_window = seg_hist_raw[hist_start : hist_start + seq_len]
                        hist_target = hist_window[:, target_hist_idx]
                        hist_srad = hist_window[:, srad_hist_idx]
                        scale_raw = self._compute_scale_raw(hist_target, hist_srad)
                        if prev_scale is None:
                            scale_val = scale_raw
                        else:
                            alpha = float(self.config.scale_ema_alpha)
                            scale_val = (1.0 - alpha) * float(prev_scale) + alpha * float(scale_raw)
                        prev_scale = float(np.clip(scale_val, self.config.scale_clip_min, self.config.scale_clip_max))
                    else:
                        prev_scale = 1.0 if prev_scale is None else prev_scale
                    X_scale.append([float(prev_scale)])

                    y_future = seg_y[fut_start : fut_end]
                    Y_abs.append(y_future)

                    # Day-ago baseline in scaled space (fallback baseline).
                    hist_target_scaled = seg_y[hist_start : fut_start]
                    baseline_dayago_scaled = day_ago_baseline(hist_target_scaled, pred_len)

                    has_srad = (srad_idx is not None) and (seg_f_raw is not None)
                    if has_srad:
                        sr_future = np.maximum(seg_f_raw[fut_start : fut_end, srad_idx], 0.0).astype(np.float32)
                        is_night = bool(np.all(sr_future <= 0))
                    else:
                        sr_future = np.zeros((pred_len,), dtype=np.float32)
                        is_night = False

                    # Potential-envelope baseline from recent 7-day history.
                    if use_potential_baseline and has_srad:
                        hist_sr = np.maximum(seg_f_raw[hist_start : fut_start, srad_idx], 0.0).astype(np.float32)
                        hist_pv_raw = np.maximum(seg_y_raw[hist_start : fut_start], 0.0).astype(np.float32)
                        hist_hr = seg_hour[hist_start : fut_start]
                        fut_hr = seg_hour[fut_start : fut_end]
                        if temp_idx is not None:
                            hist_temp = seg_f_raw[hist_start : fut_start, temp_idx].astype(np.float32)
                            fut_temp = seg_f_raw[fut_start : fut_end, temp_idx].astype(np.float32)
                        else:
                            hist_temp = None
                            fut_temp = None

                        baseline_raw = self._compute_potential_baseline_from_history(
                            hist_pv=hist_pv_raw,
                            hist_srad=hist_sr,
                            hist_hour=hist_hr,
                            fut_srad=sr_future,
                            fut_hour=fut_hr,
                            hist_temp=hist_temp,
                            fut_temp=fut_temp,
                        )
                        baseline = (baseline_raw * y_scale + y_min).astype(np.float32)
                    # Robust baseline: same-hour multi-day pv/srad ratio quantile.
                    elif use_robust_baseline and has_srad:
                        baseline_raw = robust_srad_ratio_baseline(
                            seg_y_raw[hist_start:fut_start],
                            seg_f_raw[hist_start:fut_start, srad_idx],
                            seg_hour[hist_start:fut_start],
                            sr_future,
                            seg_hour[fut_start:fut_end],
                            self.config,
                        )
                        baseline = (baseline_raw * y_scale + y_min).astype(np.float32)
                    else:
                        baseline = baseline_dayago_scaled
                    Y_baseline.append(baseline)

                    # Optional irradiance gate is only meaningful for day-ago baseline.
                    if has_srad and (not use_robust_baseline) and (not use_potential_baseline):
                        sr_hist = np.maximum(seg_f_raw[hist_start : fut_start, srad_idx], 0.0).astype(np.float32)
                        gate = irradiance_gate(sr_hist, sr_future, pred_len, self.config)
                    else:
                        gate = np.ones((pred_len,), dtype=np.float32)
                    Y_base_gate.append(gate)

                    night_mask.append(is_night)

                    T.append(seg_t[fut_start : fut_end])
                    SR_FUT.append(sr_future.astype(np.float32))
                    HIST_LAST.append(float(seg_y_raw[fut_start - 1]) if fut_start > 0 else 0.0)
                    SRC.append(str(sid))

                if stop_early:
                    break
            if stop_early:
                break

        print(
            f"Time continuity filter -> series={series_count}, "
            f"segments={total_segments}, usable_segments={usable_segments}, "
            f"samples={len(X_hist)}"
        )
        if stop_early:
            print(
                f"[DataLimit] Reached max_samples={max_samples}. "
                "Stopped dataset generation early to avoid OOM."
            )

        if len(X_hist) == 0:
            return None, None, None, None, None, None, None, None, None, None, None

        scale_arr = np.array(X_scale, dtype=np.float32).reshape(-1)
        if len(scale_arr) > 0:
            print(
                f"[Scale] mean={np.nanmean(scale_arr):.4f}, "
                f"p50={np.nanpercentile(scale_arr, 50):.4f}, "
                f"p90={np.nanpercentile(scale_arr, 90):.4f}"
            )
            
        return (
            np.array(X_hist, dtype=np.float32),
            np.array(X_fut, dtype=np.float32),
            np.array(X_scale, dtype=np.float32),
            np.array(Y_abs, dtype=np.float32),
            np.array(Y_baseline, dtype=np.float32),
            np.array(Y_base_gate, dtype=np.float32),
            np.array(night_mask, dtype=bool),
            np.array(T),
            np.array(SRC, dtype=object),
            np.array(SR_FUT, dtype=np.float32),
            np.array(HIST_LAST, dtype=np.float32),
        )

    def train_and_evaluate(self, df):
        df_proc, hist_cols, fut_cols = self.process_data(df)
        X_h, X_f, X_s, Y_abs, Y_base, Y_base_gate, night_mask, T, SRC, SR_FUT, HIST_LAST = self.create_dataset(df_proc, hist_cols, fut_cols)

        if X_h is None:
            return

        total_samples = len(X_h)
        train_end = int(total_samples * self.config.train_ratio)
        val_end = train_end + int(total_samples * self.config.val_ratio)

        X_h_tr, X_f_tr, X_s_tr = X_h[:train_end], X_f[:train_end], X_s[:train_end]
        X_h_val, X_f_val, X_s_val = X_h[train_end:val_end], X_f[train_end:val_end], X_s[train_end:val_end]
        X_h_te, X_f_te, X_s_te = X_h[val_end:], X_f[val_end:], X_s[val_end:]
        SRC_te = SRC[val_end:]
        SR_FUT_te = SR_FUT[val_end:]
        HIST_LAST_te = HIST_LAST[val_end:]
        Y_tr_abs, Y_val_abs, Y_te_abs = Y_abs[:train_end], Y_abs[train_end:val_end], Y_abs[val_end:]
        Y_tr_base, Y_val_base, Y_te_base = Y_base[:train_end], Y_base[train_end:val_end], Y_base[val_end:]
        Y_tr_gate, Y_val_gate, Y_te_gate = Y_base_gate[:train_end], Y_base_gate[train_end:val_end], Y_base_gate[val_end:]
        night_te = night_mask[val_end:]
        T_te = T[val_end:]

        baseline_mode = str(getattr(self.config, 'baseline_mode', 'dayago')).lower()
        use_gated_baseline = bool(
            getattr(self.config, 'use_srad_gated_baseline', True)
            and ('solar_radiation' in fut_cols)
            and (baseline_mode == 'dayago')
        )
        if use_gated_baseline:
            Y_tr_base_eff = Y_tr_base * Y_tr_gate
            Y_val_base_eff = Y_val_base * Y_val_gate
            Y_te_base_eff = Y_te_base * Y_te_gate
            print(
                f"[Baseline] Mode={baseline_mode}, using srad-gated baseline: min={self.config.baseline_gate_min}, "
                f"max={self.config.baseline_gate_max}, power={self.config.baseline_gate_power}, "
                f"eps={self.config.baseline_gate_eps}"
            )
        else:
            Y_tr_base_eff = Y_tr_base
            Y_val_base_eff = Y_val_base
            Y_te_base_eff = Y_te_base
            print(f"[Baseline] Mode={baseline_mode}, gate disabled.")

        # Mild history-scale correction on baseline.
        train_scales = np.asarray(X_s_tr, dtype=np.float32).reshape(-1)
        train_scales = train_scales[np.isfinite(train_scales) & (train_scales > 0)]
        if len(train_scales) > 0:
            baseline_scale_ref = float(np.nanmedian(train_scales))
        else:
            baseline_scale_ref = 1.0
        baseline_scale_ref = max(baseline_scale_ref, float(getattr(self.config, 'baseline_scale_eps', 1e-3)))

        tr_fac = self._compute_baseline_scale_factor(X_s_tr, baseline_scale_ref)
        val_fac = self._compute_baseline_scale_factor(X_s_val, baseline_scale_ref)
        te_fac = self._compute_baseline_scale_factor(X_s_te, baseline_scale_ref)
        Y_tr_base_eff = Y_tr_base_eff * tr_fac
        Y_val_base_eff = Y_val_base_eff * val_fac
        Y_te_base_eff = Y_te_base_eff * te_fac
        if len(train_scales) > 0:
            print(
                f"[BaselineScale] ref={baseline_scale_ref:.4f}, "
                f"alpha={self.config.baseline_scale_alpha}, "
                f"clip=[{self.config.baseline_scale_min}, {self.config.baseline_scale_max}]"
            )

        potential_map, quality_map, global_potential = self._build_device_quality_and_potential(df_proc)
        ramp_map, global_ramp = self._build_device_ramp_limits(df_proc)
        print(
            f"[PostProcess] potential_map={len(potential_map)}, "
            f"global_potential={global_potential:.6f}, "
            f"ramp_map={len(ramp_map)}, global_ramp={global_ramp:.4f}"
        )

        # Residual learning: model predicts correction over corrected baseline.
        Y_tr_res = Y_tr_abs - Y_tr_base_eff
        Y_val_res = Y_val_abs - Y_val_base_eff

        self.model = self.build_model(
            hist_shape=(self.config.sequence_length, len(hist_cols)),
            future_shape=(self.config.prediction_length, len(fut_cols))
        )

        callbacks = [
            EarlyStopping(
                monitor=self.config.early_stopping_monitor,
                patience=self.config.early_stopping_patience,
                min_delta=self.config.early_stopping_min_delta,
                mode="min",
                restore_best_weights=True,
                verbose=1,
            ),
            ReduceLROnPlateau(
                monitor=self.config.early_stopping_monitor,
                factor=0.5,
                patience=self.config.reduce_lr_patience,
                mode="min",
                verbose=1,
            )
        ]

        self.model.fit(
            [X_h_tr, X_f_tr, X_s_tr], Y_tr_res,
            validation_data=([X_h_val, X_f_val, X_s_val], Y_val_res),
            epochs=self.config.epochs,
            batch_size=self.config.batch_size,
            callbacks=callbacks,
            verbose=1
        )

        pred_res = self.model.predict([X_h_te, X_f_te, X_s_te])
        pred_abs_scaled = pred_res + Y_te_base_eff

        preds_real = self.scaler_y.inverse_transform(pred_abs_scaled)
        trues_real = self.scaler_y.inverse_transform(Y_te_abs)
        baseline_real = self.scaler_y.inverse_transform(Y_te_base_eff)
        baseline_raw_real = self.scaler_y.inverse_transform(Y_te_base)

        # Conservative post-processing: potential anchor uplift + ramp constraint.
        preds_real = self._apply_anchor_and_ramp(
            preds_real=preds_real,
            src_ids=SRC_te,
            sr_future=SR_FUT_te,
            hist_last=HIST_LAST_te,
            potential_map=potential_map,
            quality_map=quality_map,
            global_potential=global_potential,
            ramp_map=ramp_map,
            global_ramp=global_ramp,
        )

        # Night hard constraint: if future solar_radiation is all zero, force output to zero.
        if len(night_te) > 0:
            preds_real[night_te] = 0.0

        preds_real = np.maximum(preds_real, 0)

        mae_with_hist = mean_absolute_error(trues_real.flatten(), preds_real.flatten())
        mae_baseline = mean_absolute_error(trues_real.flatten(), baseline_real.flatten())
        mae_baseline_raw = mean_absolute_error(trues_real.flatten(), baseline_raw_real.flatten())

        err = preds_real - trues_real
        day_mask = np.asarray(SR_FUT_te, dtype=np.float32) > 0.0
        under_rate_all = float(np.mean(err < 0))
        bias_all = float(np.mean(err))
        if np.any(day_mask):
            err_day = err[day_mask]
            under_rate_day = float(np.mean(err_day < 0))
            bias_day = float(np.mean(err_day))
            p10_day = float(np.percentile(err_day, 10))
            p50_day = float(np.percentile(err_day, 50))
            p90_day = float(np.percentile(err_day, 90))
        else:
            under_rate_day = np.nan
            bias_day = np.nan
            p10_day = np.nan
            p50_day = np.nan
            p90_day = np.nan

        streaks = []
        for i in range(len(preds_real)):
            m = (np.asarray(SR_FUT_te[i], dtype=np.float32) > 0.0) & (preds_real[i] < trues_real[i])
            best = 0
            cur = 0
            for flag in m:
                if flag:
                    cur += 1
                    if cur > best:
                        best = cur
                else:
                    cur = 0
            streaks.append(best)
        max_under_streak_p95 = float(np.percentile(streaks, 95)) if len(streaks) > 0 else np.nan
        mean_under_streak = float(np.mean(streaks)) if len(streaks) > 0 else np.nan

        print(f"Baseline MAE (raw baseline): {mae_baseline_raw:.4f}")
        print(f"Baseline MAE (effective baseline): {mae_baseline:.4f}")
        print(f"Test MAE (baseline + residual): {mae_with_hist:.4f}")
        print(
            f"[Risk] under_rate_all={under_rate_all:.4f}, under_rate_day={under_rate_day:.4f}, "
            f"bias_all={bias_all:.4f}, bias_day={bias_day:.4f}"
        )
        print(
            f"[RiskDayError] p10={p10_day:.4f}, p50={p50_day:.4f}, p90={p90_day:.4f}, "
            f"under_streak_mean={mean_under_streak:.2f}, under_streak_p95={max_under_streak_p95:.2f}"
        )

        self.plot_comprehensive_diagnosis(df_proc, preds_real, trues_real, T_te, hist_cols)
        self.model.save(os.path.join(self.output_dir, 'final_model.h5'))

        joblib.dump(self.scaler_x, f"{self.output_dir}/scaler_x.pkl")
        joblib.dump(self.scaler_f, f"{self.output_dir}/scaler_f.pkl")
        joblib.dump(self.scaler_y, f"{self.output_dir}/scaler_y.pkl")
        joblib.dump(hist_cols, f"{self.output_dir}/hist_cols.pkl")
        joblib.dump(fut_cols, f"{self.output_dir}/fut_cols.pkl")
        joblib.dump(
            {
                "prediction_mode": "residual_plus_baseline",
                "baseline": (
                    "potential_envelope_from_last_7d_with_hourly_availability"
                    if baseline_mode == "potential_envelope"
                    else (
                        "robust_same_hour_multi_day_pv_srad_ratio"
                        if baseline_mode == "robust_srad_ratio"
                        else "previous_day_same_hour_from_history_window"
                    )
                ),
                "baseline_mode": baseline_mode,
                "night_zero_constraint": True,
                "gated_baseline": use_gated_baseline,
                "weather_main_scaled_by_history": bool(self.config.use_history_scale),
                "baseline_gate_min": float(getattr(self.config, 'baseline_gate_min', 0.0)),
                "baseline_gate_max": float(getattr(self.config, 'baseline_gate_max', 2.0)),
                "baseline_gate_power": float(getattr(self.config, 'baseline_gate_power', 1.0)),
                "baseline_gate_eps": float(getattr(self.config, 'baseline_gate_eps', 1e-3)),
                "baseline_days": int(getattr(self.config, 'baseline_days', 7)),
                "baseline_ratio_quantile": float(getattr(self.config, 'baseline_ratio_quantile', 0.8)),
                "baseline_min_ratio_samples": int(getattr(self.config, 'baseline_min_ratio_samples', 2)),
                "baseline_min_srad": float(getattr(self.config, 'baseline_min_srad', 20.0)),
                "baseline_ratio_clip_max": float(getattr(self.config, 'baseline_ratio_clip_max', 5.0)),
                "baseline_ratio_eps": float(getattr(self.config, 'baseline_ratio_eps', 1e-3)),
                "potential_cap_quantile": float(getattr(self.config, 'potential_cap_quantile', 0.98)),
                "potential_ratio_quantile": float(getattr(self.config, 'potential_ratio_quantile', 0.90)),
                "potential_avail_quantile": float(getattr(self.config, 'potential_avail_quantile', 0.70)),
                "potential_day_min_srad": float(getattr(self.config, 'potential_day_min_srad', 50.0)),
                "potential_ratio_min_srad": float(getattr(self.config, 'potential_ratio_min_srad', 200.0)),
                "potential_avail_min": float(getattr(self.config, 'potential_avail_min', 0.75)),
                "potential_avail_max": float(getattr(self.config, 'potential_avail_max', 1.05)),
                "potential_avail_shrink_k": float(getattr(self.config, 'potential_avail_shrink_k', 12.0)),
                "potential_temp_beta": float(getattr(self.config, 'potential_temp_beta', 0.0)),
                "potential_temp_clip_min": float(getattr(self.config, 'potential_temp_clip_min', 0.7)),
                "potential_temp_clip_max": float(getattr(self.config, 'potential_temp_clip_max', 1.1)),
                "potential_cap_margin": float(getattr(self.config, 'potential_cap_margin', 1.05)),
                "potential_eps": float(getattr(self.config, 'potential_eps', 1e-3)),
                "use_history_scaled_baseline": bool(getattr(self.config, 'use_history_scaled_baseline', True)),
                "baseline_scale_alpha": float(getattr(self.config, 'baseline_scale_alpha', 0.5)),
                "baseline_scale_min": float(getattr(self.config, 'baseline_scale_min', 0.85)),
                "baseline_scale_max": float(getattr(self.config, 'baseline_scale_max', 1.15)),
                "baseline_scale_eps": float(getattr(self.config, 'baseline_scale_eps', 1e-3)),
                "baseline_scale_ref": float(baseline_scale_ref),
                "use_potential_anchor": bool(getattr(self.config, 'use_potential_anchor', True)),
                "potential_min_srad": float(getattr(self.config, 'potential_min_srad', 200.0)),
                "potential_quality_high_threshold": float(getattr(self.config, 'potential_quality_high_threshold', 0.7)),
                "potential_gate": float(getattr(self.config, 'potential_gate', 0.3)),
                "potential_margin": float(getattr(self.config, 'potential_margin', 0.0)),
                "potential_uplift_cap": float(getattr(self.config, 'potential_uplift_cap', 0.30)),
                "global_potential": float(global_potential),
                "device_potential_map": potential_map,
                "device_quality_map": quality_map,
                "use_ramp_constraint": bool(getattr(self.config, 'use_ramp_constraint', True)),
                "ramp_quantile": float(getattr(self.config, 'ramp_quantile', 0.90)),
                "ramp_min": float(getattr(self.config, 'ramp_min', 5.0)),
                "global_ramp": float(global_ramp),
                "device_ramp_map": ramp_map,
            },
            f"{self.output_dir}/prediction_meta.pkl",
        )
        print("Artifacts saved successfully.")

    def plot_comprehensive_diagnosis(self, df_full, preds, trues, times, model_features):
        """
        缁樺埗鎵€鏈夌浉鍏崇壒寰佺殑鈥滃叏瀹剁鈥濓紝甯姪鐢ㄦ埛涓€鐪肩湅绌块棶棰?
        """
        print("Generating comprehensive diagnosis plot...")
        
        # 1. 鎷兼帴棰勬祴缁撴灉涓轰竴缁存椂闂村簭鍒?
        flat_pred_t, flat_pred_y, flat_true_y = [], [], []
        step = self.config.prediction_length
        for i in range(0, len(preds), step):
            if i >= len(preds):
                break
            flat_pred_t.extend(times[i])
            flat_pred_y.extend(preds[i])
            flat_true_y.extend(trues[i])
            
        # 鍒涘缓涓€涓复鏃?DataFrame 鐢ㄤ簬缁樺浘 (鍙寘鍚娴嬫椂娈?
        plot_df = pd.DataFrame({
            'datetime': flat_pred_t,
            'Prediction': flat_pred_y,
            'Actual': flat_true_y
        })
        
        # 灏嗗師濮嬫暟鎹?df_full merge 杩涙潵锛屼互鑾峰彇褰撳ぉ鐨勭湡瀹炲ぉ姘旂壒寰?
        # 娉ㄦ剰锛氳繖閲屾垜浠€氳繃 datetime 杩炴帴锛岀‘淇濇嬁鍒扮殑鏄綋澶╃殑鐪熷疄璁板綍
        plot_df = pd.merge(plot_df, df_full, on='datetime', how='left')
        
        # 2. 瀹氫箟瑕佺敾鍝簺鐗瑰緛
        # 蹇呯敾鐗瑰緛
        features_to_plot = ['solar_radiation', 'temp_mean', 'humidity']
        # 瀚岀枒鐗瑰緛 (鍗充娇娌¤繘妯″瀷锛屼篃瑕佺敾鍑烘潵鐪嬫槸鍚﹀瓨鍦ㄧ浉鍏虫€?
        suspects = ['wind_power', 'precipitation', 'Wp']
        for s in suspects:
            if s in df_full.columns and s not in features_to_plot:
                features_to_plot.append(s)
        
        # 3. 寮€濮嬬粯鍥?
        n_rows = 1 + len(features_to_plot) # 绗?琛岀敾棰勬祴瀵规瘮锛屽悗闈㈢敾鐗瑰緛
        fig, axes = plt.subplots(n_rows, 1, figsize=(18, 3 * n_rows), sharex=True)
        
        # --- 瀛愬浘 1: 棰勬祴 vs 鐪熷疄 ---
        ax0 = axes[0]
        ax0.plot(plot_df['datetime'], plot_df['Actual'], label='Actual Power', color='blue', linewidth=1.5, alpha=0.6)
        ax0.plot(plot_df['datetime'], plot_df['Prediction'], label='Model Prediction', color='red', linestyle='--', linewidth=2.0)
        ax0.set_title('MAIN: Prediction vs Actual (Look for discrepancies)', fontsize=14, fontweight='bold')
        ax0.set_ylabel('Power (kW)')
        ax0.legend(loc='upper right')
        ax0.grid(True, alpha=0.3)
        
        # --- 瀛愬浘 2~N: 鍚勪釜鐗瑰緛 ---
        for i, feature in enumerate(features_to_plot):
            ax = axes[i+1]
            if feature in plot_df.columns:
                # 鍒ゆ柇璇ョ壒寰佹槸鍚﹁妯″瀷浣跨敤浜?
                is_used = feature in model_features
                status_str = "[USED IN MODEL]" if is_used else "[NOT USED / REFERENCE ONLY]"
                color = 'green' if is_used else 'gray' # 鐢ㄩ鑹插尯鍒?
                
                ax.plot(plot_df['datetime'], plot_df[feature], label=f'{feature}', color=color, linewidth=1.5)
                ax.set_title(f'Feature: {feature}  {status_str}', fontsize=12)
                ax.set_ylabel(feature)
                ax.legend(loc='upper right')
                ax.grid(True, alpha=0.3)
                
                # 濡傛灉鏄閫燂紝鏍囪涓€涓?8m/s 鐨勮鎴掔嚎
                if 'wind' in feature.lower() or feature == 'Wp':
                    ax.axhline(y=8, color='red', linestyle=':', alpha=0.5, label='High Wind Threshold?')
            else:
                ax.text(0.5, 0.5, f'Feature {feature} not found in data', ha='center')

        plt.gca().xaxis.set_major_formatter(mdates.DateFormatter('%m-%d'))
        plt.tight_layout()
        
        save_path = os.path.join(self.output_dir, 'comprehensive_feature_diagnosis.png')
        plt.savefig(save_path, dpi=300, bbox_inches='tight')
        print(f"Saved diagnosis plot to: {save_path}")

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--train_data_path",
        default="/mnt/workspace/PV_0317/data_v2_local",
        help="Path to one parquet file or a directory containing parquet files."
    )
    parser.add_argument("--output_dir", default="/mnt/workspace/PV_0317/pv_forecast_output/PV_scable")
    parser.add_argument(
        "--corr_threshold",
        type=float,
        default=0.4,
        help="Keep file only when |pearson_day(srad,pv)| > corr_threshold (default: 0.4).",
    )
    parser.add_argument(
        "--max_samples",
        type=int,
        default=150000,
        help="Maximum generated training samples before early stop to avoid OOM (default: 150000). Use <=0 for no limit.",
    )
    parser.add_argument(
        "--early_stop_patience",
        type=int,
        default=30,
        help="Early stopping patience on val_loss (default: 30).",
    )
    parser.add_argument(
        "--early_stop_min_delta",
        type=float,
        default=1e-4,
        help="Minimum val_loss improvement to be considered convergence progress (default: 1e-4).",
    )
    parser.add_argument(
        "--reduce_lr_patience",
        type=int,
        default=10,
        help="ReduceLROnPlateau patience on val_loss (default: 10).",
    )
    parser.add_argument(
        "--max_train_files",
        type=int,
        default=30,
        help="Maximum number of filtered parquet files used for training when input is a directory (default: 20). Use <=0 for all filtered files.",
    )
    parser.add_argument(
        "--file_sample_seed",
        type=int,
        default=42,
        help="Random seed used when sampling filtered files (default: 42).",
    )
    parser.add_argument(
        "--baseline_mode",
        choices=["dayago", "robust_srad_ratio", "potential_envelope"],
        default="potential_envelope",
        help="Baseline strategy: dayago / robust_srad_ratio / potential_envelope (default: potential_envelope).",
    )
    parser.add_argument(
        "--baseline_days",
        type=int,
        default=7,
        help="Number of previous days used by robust_srad_ratio baseline (default: 7).",
    )
    parser.add_argument(
        "--baseline_ratio_quantile",
        type=float,
        default=0.8,
        help="Quantile of historical pv/srad ratio for robust baseline (default: 0.8).",
    )
    parser.add_argument(
        "--baseline_min_ratio_samples",
        type=int,
        default=2,
        help="Minimum historical ratio samples required before using quantile baseline (default: 2).",
    )
    parser.add_argument(
        "--baseline_min_srad",
        type=float,
        default=20.0,
        help="Minimum historical srad to include pv/srad ratio sample (default: 20.0).",
    )
    parser.add_argument(
        "--baseline_ratio_clip_max",
        type=float,
        default=5.0,
        help="Upper clip for pv/srad ratio in robust baseline (default: 5.0).",
    )
    parser.add_argument(
        "--baseline_ratio_eps",
        type=float,
        default=1e-3,
        help="Numerical epsilon for pv/srad ratio in robust baseline (default: 1e-3).",
    )
    parser.add_argument(
        "--potential_cap_quantile",
        type=float,
        default=0.98,
        help="Quantile of daytime PV to estimate 7-day potential cap.",
    )
    parser.add_argument(
        "--potential_ratio_quantile",
        type=float,
        default=0.90,
        help="Quantile of pv/srad ratio to estimate potential conversion.",
    )
    parser.add_argument(
        "--potential_avail_quantile",
        type=float,
        default=0.70,
        help="Quantile of historical availability ratio used for expected output.",
    )
    parser.add_argument(
        "--potential_day_min_srad",
        type=float,
        default=50.0,
        help="Minimum srad considered as daytime for potential-envelope baseline.",
    )
    parser.add_argument(
        "--potential_ratio_min_srad",
        type=float,
        default=200.0,
        help="Minimum srad used when estimating pv/srad conversion ratio.",
    )
    parser.add_argument(
        "--potential_avail_min",
        type=float,
        default=0.75,
        help="Lower clip bound for future availability factor.",
    )
    parser.add_argument(
        "--potential_avail_max",
        type=float,
        default=1.05,
        help="Upper clip bound for future availability factor.",
    )
    parser.add_argument(
        "--potential_avail_shrink_k",
        type=float,
        default=12.0,
        help="Shrink strength from hour-level availability to global availability.",
    )
    parser.add_argument(
        "--potential_temp_beta",
        type=float,
        default=0.0,
        help="Linear temperature factor beta: factor = 1 + beta*(T-25).",
    )
    parser.add_argument(
        "--potential_cap_margin",
        type=float,
        default=1.05,
        help="Upper margin multiplier on potential cap when forming expected baseline.",
    )
    parser.add_argument(
        "--disable_srad_gated_baseline",
        action="store_true",
        help="Disable irradiance-ratio gating on day-ago baseline.",
    )
    parser.add_argument(
        "--baseline_gate_min",
        type=float,
        default=0.0,
        help="Lower clip bound for baseline gate ratio (default: 0.0).",
    )
    parser.add_argument(
        "--baseline_gate_max",
        type=float,
        default=2.0,
        help="Upper clip bound for baseline gate ratio (default: 2.0).",
    )
    parser.add_argument(
        "--baseline_gate_power",
        type=float,
        default=1.0,
        help="Power transform for baseline gate ratio (default: 1.0).",
    )
    parser.add_argument(
        "--baseline_gate_eps",
        type=float,
        default=1e-3,
        help="Numerical epsilon for baseline gate ratio (default: 1e-3).",
    )
    parser.add_argument(
        "--disable_potential_anchor",
        action="store_true",
        help="Disable conservative potential-anchor uplift postprocess.",
    )
    parser.add_argument(
        "--potential_quality_high_threshold",
        type=float,
        default=0.7,
        help="Only apply potential-anchor uplift for devices with pearson_day >= this threshold.",
    )
    parser.add_argument(
        "--potential_gate",
        type=float,
        default=0.3,
        help="Conservative uplift gate for potential-anchor correction.",
    )
    parser.add_argument(
        "--potential_uplift_cap",
        type=float,
        default=0.30,
        help="Max uplift ratio vs anchor per step (default: 0.30).",
    )
    parser.add_argument(
        "--potential_min_srad",
        type=float,
        default=200.0,
        help="Minimum srad to activate potential-anchor uplift.",
    )
    parser.add_argument(
        "--disable_ramp_constraint",
        action="store_true",
        help="Disable ramp-rate constraint postprocess.",
    )
    parser.add_argument(
        "--ramp_quantile",
        type=float,
        default=0.90,
        help="Quantile of historical absolute ramp used as per-device ramp limit.",
    )
    parser.add_argument(
        "--ramp_min",
        type=float,
        default=5.0,
        help="Minimum ramp limit floor (default: 5.0).",
    )
    args = parser.parse_args()
    
    try:
        train_path = args.train_data_path
        input_is_file = os.path.isfile(train_path)
        if input_is_file:
            candidate_parquet_files = [train_path]
            print(f"[Input] train_data_path is a file, using this file for training: {train_path}")
        else:
            if not os.path.isdir(train_path):
                raise FileNotFoundError(
                    f"train_data_path must be an existing directory or a parquet file: {train_path}"
                )
            candidate_parquet_files = sorted(glob.glob(os.path.join(train_path, "**", "*.parquet"), recursive=True))
            if not candidate_parquet_files:
                raise FileNotFoundError(f"No parquet files found in directory: {train_path}")
            print(f"[Input] Found {len(candidate_parquet_files)} parquet files in directory: {train_path}")

        # First pass: scan all candidate files and keep only files that pass cleaning/correlation rules.
        file_reports = []
        filtered_files = []
        total_neg_rows_removed = 0
        for fp in candidate_parquet_files:
            part = pd.read_parquet(fp)
            cleaned_part, info = clean_and_select_file(part, corr_threshold=args.corr_threshold)
            info_row = {
                'file': fp,
                'status': info['status'],
                'srad_col': info['srad_col'],
                'pv_col': info['pv_col'],
                'neg_rows_removed': info['neg_rows_removed'],
                'pearson_day': info['pearson_day'],
                'rows_day': info['rows_day'],
            }
            file_reports.append(info_row)
            total_neg_rows_removed += int(info['neg_rows_removed'])
            if cleaned_part is not None:
                filtered_files.append(fp)

        report_df = pd.DataFrame(file_reports)
        status_counts = report_df['status'].value_counts().to_dict() if len(report_df) > 0 else {}
        print(f"[DataCleaning] Status counts: {status_counts}")
        print(f"[DataCleaning] Total rows removed by srad < 0: {total_neg_rows_removed}")
        print(f"[DataCleaning] Correlation threshold: |pearson_day| > {args.corr_threshold}")

        drop_corr_df = report_df.loc[report_df['status'] == 'dropped_by_corr_threshold'].copy()
        if len(drop_corr_df) > 0:
            print(f"[DataCleaning] Dropped {len(drop_corr_df)} files by corr threshold (showing first 20).")
            show_df = drop_corr_df[['file', 'pearson_day', 'rows_day']].head(20)
            for _, row in show_df.iterrows():
                print(
                    f"  - {row['file']} | pearson_day={row['pearson_day']:.6f} | rows_day={int(row['rows_day'])}"
                )
            if len(drop_corr_df) > 20:
                print(f"  ... and {len(drop_corr_df) - 20} more files.")

        if not filtered_files:
            raise ValueError("All parquet files were dropped by cleaning/correlation rules.")

        # Second step: sample a subset from filtered files for training to control scale.
        if input_is_file:
            selected_train_files = filtered_files
        else:
            max_train_files = int(args.max_train_files)
            if max_train_files > 0 and len(filtered_files) > max_train_files:
                rng = np.random.default_rng(args.file_sample_seed)
                selected_train_files = sorted(
                    rng.choice(filtered_files, size=max_train_files, replace=False).tolist()
                )
                print(
                    f"[Sampling] Selected {len(selected_train_files)} files from {len(filtered_files)} filtered files "
                    f"(seed={args.file_sample_seed})."
                )
            else:
                selected_train_files = filtered_files
                print(
                    f"[Sampling] Using all {len(selected_train_files)} filtered files for training "
                    f"(max_train_files={args.max_train_files})."
                )

        if len(selected_train_files) == 1:
            print(f"[Sampling] Selected training file: {selected_train_files[0]}")
        else:
            print("[Sampling] Training files (showing first 20):")
            for fp in selected_train_files[:20]:
                print(f"  - {fp}")
            if len(selected_train_files) > 20:
                print(f"  ... and {len(selected_train_files) - 20} more files.")

        # Second pass: re-read only selected files and build training dataframe.
        frames = []
        for fp in selected_train_files:
            part = pd.read_parquet(fp)
            cleaned_part, _ = clean_and_select_file(part, corr_threshold=args.corr_threshold)
            if cleaned_part is None:
                # Defensive guard in case data changed between two passes.
                print(f"[Warning] File dropped in second-pass cleaning, skipping: {fp}")
                continue
            cleaned_part['__source_file'] = os.path.basename(fp)
            frames.append(cleaned_part)

        if not frames:
            raise ValueError("No parquet files left after second-pass cleaning.")

        print(f"[DataCleaning] Kept {len(frames)} parquet files for training.")
        df = pd.concat(frames, ignore_index=True, sort=False)
        
        if 'target' not in df.columns:
            if 'pv_total_power' in df.columns:
                df = df.rename(columns={'pv_total_power': 'target'})
            elif 'e_load_total' in df.columns:
                df = df.rename(columns={'e_load_total': 'target'})

        rename_map = {'data_time': 'datetime', 'hum': 'humidity', 'prcp': 'precipitation', 'srad': 'solar_radiation', 'Wp': 'wind_power'}
        df = df.rename(columns={k:v for k,v in rename_map.items() if k in df.columns})

        if 'target' not in df.columns:
            raise ValueError("Missing target column. Provide one of: target / pv_total_power / e_load_total.")
        
        if np.issubdtype(df['datetime'].dtype, np.number):
            df['datetime'] = pd.to_datetime(df['datetime'], unit='ms')
        else:
            df['datetime'] = pd.to_datetime(df['datetime'])

        before_len = len(df)
        dedup_keys = ['datetime']
        if '__source_file' in df.columns:
            dedup_keys = ['__source_file', 'datetime']
            df = df.dropna(subset=['datetime']).sort_values(['__source_file', 'datetime'])
        else:
            df = df.dropna(subset=['datetime']).sort_values('datetime')
        df = df.drop_duplicates(subset=dedup_keys, keep='last').reset_index(drop=True)
        after_len = len(df)
        if after_len < before_len:
            print(f"Removed {before_len - after_len} rows with duplicated/invalid datetime.")
        
        print(f"Data Range: {df['datetime'].min()} to {df['datetime'].max()}")
        
        if len(df) < 200:
            print("Data too small.")
            return 2

        trainer = PVPowerTrainer(output_dir=args.output_dir)
        trainer.config.max_samples = args.max_samples
        trainer.config.early_stopping_patience = args.early_stop_patience
        trainer.config.early_stopping_min_delta = args.early_stop_min_delta
        trainer.config.reduce_lr_patience = args.reduce_lr_patience
        trainer.config.baseline_mode = args.baseline_mode
        trainer.config.baseline_days = args.baseline_days
        trainer.config.baseline_ratio_quantile = args.baseline_ratio_quantile
        trainer.config.baseline_min_ratio_samples = args.baseline_min_ratio_samples
        trainer.config.baseline_min_srad = args.baseline_min_srad
        trainer.config.baseline_ratio_clip_max = args.baseline_ratio_clip_max
        trainer.config.baseline_ratio_eps = args.baseline_ratio_eps
        trainer.config.potential_cap_quantile = args.potential_cap_quantile
        trainer.config.potential_ratio_quantile = args.potential_ratio_quantile
        trainer.config.potential_avail_quantile = args.potential_avail_quantile
        trainer.config.potential_day_min_srad = args.potential_day_min_srad
        trainer.config.potential_ratio_min_srad = args.potential_ratio_min_srad
        trainer.config.potential_avail_min = args.potential_avail_min
        trainer.config.potential_avail_max = args.potential_avail_max
        trainer.config.potential_avail_shrink_k = args.potential_avail_shrink_k
        trainer.config.potential_temp_beta = args.potential_temp_beta
        trainer.config.potential_cap_margin = args.potential_cap_margin
        trainer.config.use_srad_gated_baseline = not args.disable_srad_gated_baseline
        trainer.config.baseline_gate_min = args.baseline_gate_min
        trainer.config.baseline_gate_max = args.baseline_gate_max
        trainer.config.baseline_gate_power = args.baseline_gate_power
        trainer.config.baseline_gate_eps = args.baseline_gate_eps
        trainer.config.use_potential_anchor = not args.disable_potential_anchor
        trainer.config.potential_quality_high_threshold = args.potential_quality_high_threshold
        trainer.config.potential_gate = args.potential_gate
        trainer.config.potential_uplift_cap = args.potential_uplift_cap
        trainer.config.potential_min_srad = args.potential_min_srad
        trainer.config.use_ramp_constraint = not args.disable_ramp_constraint
        trainer.config.ramp_quantile = args.ramp_quantile
        trainer.config.ramp_min = args.ramp_min
        print(f"[Config] max_samples={trainer.config.max_samples}")
        print(
            f"[Config] early_stop monitor={trainer.config.early_stopping_monitor}, "
            f"patience={trainer.config.early_stopping_patience}, "
            f"min_delta={trainer.config.early_stopping_min_delta}"
        )
        print(f"[Config] reduce_lr_patience={trainer.config.reduce_lr_patience}")
        print("[Config] prediction_strategy=residual_plus_baseline_with_history_scale")
        print(
            f"[Config] baseline_mode={trainer.config.baseline_mode}, "
            f"potential_q(cap/ratio/avail)=({trainer.config.potential_cap_quantile}, "
            f"{trainer.config.potential_ratio_quantile}, {trainer.config.potential_avail_quantile}), "
            f"avail_clip=[{trainer.config.potential_avail_min}, {trainer.config.potential_avail_max}]"
        )
        print(
            f"[Config] potential_anchor={trainer.config.use_potential_anchor}, "
            f"quality_thr={trainer.config.potential_quality_high_threshold}, "
            f"gate={trainer.config.potential_gate}, "
            f"uplift_cap={trainer.config.potential_uplift_cap}"
        )
        print(
            f"[Config] ramp_constraint={trainer.config.use_ramp_constraint}, "
            f"ramp_q={trainer.config.ramp_quantile}, ramp_min={trainer.config.ramp_min}"
        )
        print(
            f"[Config] max_train_files={args.max_train_files}, "
            f"file_sample_seed={args.file_sample_seed}"
        )
        trainer.train_and_evaluate(df)
        return 0
        
    except Exception:
        import traceback
        traceback.print_exc()
        return 1
if __name__ == "__main__":
    raise SystemExit(main())

