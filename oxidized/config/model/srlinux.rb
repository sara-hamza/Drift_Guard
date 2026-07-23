# Oxidized model for Nokia SR Linux.
#
# SR Linux has no built-in Oxidized model (the shipped `sros`/`srosmd` models are for
# classic SR OS, a different NOS). SR Linux exposes its running config over SSH, so we
# connect in SSH-exec mode (no interactive pager or multi-line prompt to fight).
#
# WHY JSON AND NOT THE NATIVE CURLY-BRACE FORMAT
# ----------------------------------------------
# `info from running` renders the datastore in SR Linux's native tree format. That
# output is unusable here because of a collision with Oxidized's banner handling:
#
#   * SR Linux's `system banner login-banner` value is multi-line dotted ASCII art, and
#     the device also presents that same art as its SSH login banner.
#   * Oxidized strips the login banner by cutting everything up to its LAST occurrence
#     in the captured stream. The art appears twice — once as the real banner, once as
#     the `login-banner` config value — so the cut lands on the config's copy.
#   * Result: every backup silently lost its head. Measured on r1, a 2249-line config
#     was stored as 247 lines: the entire `acl` section, ALL `interface` blocks, and
#     most of `system` were discarded, leaving only the banner's closing quote onward.
#
# Rendering as JSON removes the collision by construction: the banner becomes a single
# escaped string value, so the raw multi-line art never appears in the output and there
# is nothing for the banner strip to match. It also gives the parser-engine a
# deterministic tree instead of a format that must be re-tokenized.
#
# Verified: `info from running | as json` returns the complete datastore over an SSH
# exec channel (2421 lines on r1, valid JSON, all interfaces present).
class SRLinux < Oxidized::Model
  using Refinements

  # JSON output carries no comment syntax, but a comment token must still be declared.
  comment '# '

  cmd 'info from running | as json' do |cfg|
    cfg.strip << "\n"
  end

  cfg :ssh do
    # Use an SSH exec channel (matches `ssh host 'info from running | as json'`)
    # instead of an interactive shell.
    exec true
  end
end
