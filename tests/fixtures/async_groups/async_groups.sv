// #276: crossings between two clocks SDC declares asynchronous
// (async_groups.sdc). set_clock_groups means "do not time these paths" to a
// timing tool; a CDC review reads it as "every crossing needs a
// synchronizer", so only the synchronized crossing stays suppressed.
module ag_top (
    input  logic       clk_a,
    input  logic       clk_b,
    input  logic       d,
    input  logic [7:0] bus,
    output logic       sync_o,
    output logic       raw_o,
    output logic       waived_o,
    output logic [7:0] bus_o
);
  logic       flag_q, raw_q, waived_q;
  logic [7:0] bus_q;
  always_ff @(posedge clk_a) begin
    flag_q   <= d;
    raw_q    <= d;
    waived_q <= d;
    bus_q    <= bus;
  end

  // 1. A 2-flop synchronizer: suppressed, as before #276.
  logic flag_m, flag_s;
  always_ff @(posedge clk_b) begin
    flag_m <= flag_q;
    flag_s <= flag_m;
  end
  assign sync_o = flag_s;

  // 2. Unsynchronized, straight into logic: listed, `declared_async`.
  logic raw_r;
  always_ff @(posedge clk_b) raw_r <= raw_q ^ d;
  assign raw_o = raw_r;

  // 3. Unsynchronized, but an endpoint set_false_path waives it: suppressed.
  logic waived_r;
  always_ff @(posedge clk_b) waived_r <= waived_q ^ d;
  assign waived_o = waived_r;

  // 4. A multi-bit bus through two flops (unsafe `multi_bit_n_flop`): listed.
  logic [7:0] bus_m, bus_s;
  always_ff @(posedge clk_b) begin
    bus_m <= bus_q;
    bus_s <= bus_m;
  end
  assign bus_o = bus_s;
endmodule
