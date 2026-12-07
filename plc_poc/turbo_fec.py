"""Vectorized double-binary turbo decoder for the hpgp-emis-rx RF receiver.

Uses the receiver's HomePlug trellis and interleaver definitions. Incoming LLRs,
extrinsic probability convention, clipping and iteration counts match its FECDecoder.
"""
from functools import lru_cache

import numpy as np
from scipy.special import expit


@lru_cache(maxsize=3)
def tables(block_bytes):
    from hpgprx.ConvolutionalCodes import HomePlugAVConvolutionalCode, Trellis
    from hpgprx.Turbo import TurboInterleaver
    length = block_bytes * 8
    trellis = Trellis(HomePlugAVConvolutionalCode(), length // 2 + 1, 3, False)
    interleaver = TurboInterleaver()
    indices = interleaver.interleave(length, interleaver.params[block_bytes][4], range(length))
    bits = np.array(trellis.transitioninputs + trellis.transitioncodewords, dtype=bool)
    return trellis.transitionvaliditymatrix, bits, np.array(indices), np.argsort(indices)


def posterior(prior, received, valid, bits):
    size = len(prior)
    transition = np.broadcast_to(valid, (size, *valid.shape)).copy()
    for channel, mask in enumerate(bits):
        pair = prior[:, channel] if channel < 2 else received[:, channel - 2]
        transition *= np.where(mask, pair[:, 1, None, None], pair[:, 0, None, None])

    # alpha[t] and beta[t] bound opposite sides of the transition at time t.
    forward = np.empty((size, valid.shape[0]))
    backward = np.empty_like(forward)
    forward[0] = backward[-1] = 1.0 / valid.shape[0]
    for t in range(1, size):
        f = forward[t-1] @ transition[t-1]
        forward[t] = f / f.sum()
        b = transition[-t] @ backward[-t]
        backward[-t-1] = b / b.sum()
    joint = forward[:, :, None] * transition * backward[:, None, :]
    joint /= joint.sum(axis=(1, 2), keepdims=True)
    probability = np.empty_like(prior)
    for channel, mask in enumerate(bits[:2]):
        probability[:, channel, 0] = joint[:, mask].sum(axis=1)
        probability[:, channel, 1] = joint[:, ~mask].sum(axis=1)
    return np.clip(probability, 1e-13, 1.-1e-13)


def turbo_decode(information, parity, block_bytes, iterations):
    valid, masks, order, inverse = tables(block_bytes)
    def probabilities(llr):
        return np.clip(np.stack((expit(-llr), expit(llr)), axis=-1), 1e-13, 1.-1e-13)
    def extrinsics(post, prior, rx):
        ratio = (post / prior) / rx[:, :2]
        return np.clip(1. - ratio / ratio.sum(axis=2, keepdims=True), 1e-13, 1.-1e-13)
    info = probabilities(np.asarray(information))
    check = probabilities(np.asarray(parity))
    rx = np.concatenate((info.reshape(-1, 2, 2), check[::2, None, :]), axis=1)
    permuted = np.concatenate((info[order].reshape(-1, 2, 2), check[1::2, None, :]), axis=1)
    prior = np.full((len(rx), 2, 2), .5)
    for _ in range(iterations):
        post = posterior(prior, rx, valid, masks)
        other = extrinsics(post, prior, rx).reshape(-1, 2)[order].reshape(prior.shape)
        post = posterior(other, permuted, valid, masks)
        prior = extrinsics(post, other, permuted).reshape(-1, 2)[inverse].reshape(prior.shape)
    pairs = post.reshape(-1, 2)[inverse]
    return (pairs[:, 0] > pairs[:, 1]).astype(int)
