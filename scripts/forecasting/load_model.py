from __future__ import annotations

import numpy as np
import tensorflow as tf


QUANTILES = [0.1, 0.5, 0.9]
QUANTILE_WEIGHTS = [0.2, 0.6, 0.2]
SEQ_LEN = 168
PRED_LEN = 24
TARGET_NORMALIZATION_COL = "load_p95"
TARGET_SCALE_EPS = 1e-6
TARGET_NORM_CLIP_MIN = 0.0
TARGET_NORM_CLIP_MAX = 2.5


def target_scale_from_profile(profile):
    scale = profile.get(TARGET_NORMALIZATION_COL)
    if scale is None or not np.isfinite(scale) or scale <= TARGET_SCALE_EPS:
        scale = profile.get("load_mean")
    if scale is None or not np.isfinite(scale) or scale <= TARGET_SCALE_EPS:
        scale = profile.get("load_max")
    if scale is None or not np.isfinite(scale) or scale <= TARGET_SCALE_EPS:
        return 1.0
    return float(scale)


def quantile_loss(quantiles, weights=None):
    quantile_values = tf.constant(quantiles, dtype=tf.float32)
    quantile_weights = tf.constant(weights or [1.0] * len(quantiles), dtype=tf.float32)

    def loss(y_true, y_pred):
        error = tf.expand_dims(y_true, axis=-1) - y_pred
        pinball = tf.maximum(quantile_values * error, (quantile_values - 1.0) * error)
        return tf.reduce_mean(pinball * quantile_weights)

    return loss


def median_mae(y_true, y_pred):
    return tf.reduce_mean(tf.abs(y_true - y_pred[:, :, 1]))


class PositionalEncoding(tf.keras.layers.Layer):
    def __init__(self, d_model, max_len=5000, **kwargs):
        super().__init__(**kwargs)
        position = np.arange(max_len)[:, np.newaxis]
        index = np.arange(d_model)[np.newaxis, :]
        rates = 1 / np.power(10000, (2 * (index // 2)) / np.float32(d_model))
        angles = position * rates
        encoding = np.zeros((max_len, d_model))
        encoding[:, 0::2] = np.sin(angles[:, 0::2])
        encoding[:, 1::2] = np.cos(angles[:, 1::2])
        self.encoding = tf.cast(encoding[np.newaxis, ...], tf.float32)

    def call(self, value):
        return value + self.encoding[:, : tf.shape(value)[1], :]


class QuantileTransformerFusion(tf.keras.Model):
    def __init__(
        self,
        profile_dim,
        pred_len=PRED_LEN,
        quantile_count=len(QUANTILES),
        d_model=64,
        num_heads=4,
        ff_dim=256,
        num_layers=2,
    ):
        super().__init__()
        self.pred_len = pred_len
        self.quantile_count = quantile_count
        self.hist_proj = tf.keras.layers.Dense(d_model)
        self.pos_encoder = PositionalEncoding(d_model)
        self.enc_layers = [
            {
                "mha": tf.keras.layers.MultiHeadAttention(
                    num_heads=num_heads,
                    key_dim=d_model // num_heads,
                ),
                "ffn": tf.keras.Sequential(
                    [
                        tf.keras.layers.Dense(ff_dim, activation="relu"),
                        tf.keras.layers.Dense(d_model),
                    ]
                ),
                "ln1": tf.keras.layers.LayerNormalization(epsilon=1e-6),
                "ln2": tf.keras.layers.LayerNormalization(epsilon=1e-6),
            }
            for _ in range(num_layers)
        ]
        self.fut_proj = tf.keras.layers.Dense(32, activation="relu")
        self.profile_fc = tf.keras.Sequential(
            [
                tf.keras.layers.InputLayer(shape=(profile_dim,)),
                tf.keras.layers.Dense(32, activation="relu"),
                tf.keras.layers.Dense(16, activation="relu"),
            ]
        )
        self.final_fc = tf.keras.Sequential(
            [
                tf.keras.layers.Dense(128, activation="relu"),
                tf.keras.layers.Dense(pred_len * quantile_count),
            ]
        )

    def call(self, inputs, training=False):
        history, future, profile = inputs
        value = self.pos_encoder(self.hist_proj(history))
        for layer in self.enc_layers:
            attention = layer["mha"](value, value, training=training)
            value = layer["ln1"](value + attention)
            value = layer["ln2"](value + layer["ffn"](value))
        history_context = value[:, -1, :]
        future_context = tf.keras.layers.Flatten()(self.fut_proj(future))
        profile_context = self.profile_fc(profile)
        combined = tf.concat([history_context, future_context, profile_context], axis=-1)

        raw = self.final_fc(combined)
        raw = tf.reshape(raw, (-1, self.pred_len, self.quantile_count))
        p50 = tf.sigmoid(raw[:, :, 1])
        p10 = p50 * (1.0 - tf.sigmoid(raw[:, :, 0]))
        p90 = p50 + (1.0 - p50) * tf.sigmoid(raw[:, :, 2])
        return tf.stack([p10, p50, p90], axis=-1)
