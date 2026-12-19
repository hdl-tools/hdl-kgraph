// #190 negatives. None of these crossings may count as synchronized.
module sync_negative_top (
    input  logic       clk_a,
    input  logic       clk_b,
    input  logic       en_b,
    input  logic       d,
    input  logic [7:0] bus,
    output logic [7:0] out_raw,
    output logic [7:0] out_bus,
    output logic       out_comb,
    output logic       out_inproc,
    output logic       out_fan,
    output logic       out_fan_y
);
  logic       a_raw_q, a_comb_q, a_inproc_q, a_fan_q;
  logic [7:0] a_bus_q, a_bin_q;

  always_ff @(posedge clk_a) begin
    a_raw_q    <= d;
    a_comb_q   <= d;
    a_inproc_q <= d;
    a_fan_q    <= d;
    a_bus_q    <= bus;
    a_bin_q    <= bus;
  end

  // 1. Raw multi-bit crossing straight into destination logic: null.
  logic [7:0] raw_q;
  always_ff @(posedge clk_b) raw_q <= a_bin_q + 8'd1;
  assign out_raw = raw_q;

  // 2. A binary (not gray) bus through a 2-FF synchronizer, bit by bit:
  //    multi_bit_n_flop — still counted as unsynchronized.
  logic [7:0] bus_m, bus_s;
  always_ff @(posedge clk_b) begin
    bus_m <= a_bus_q;
    bus_s <= bus_m;
  end
  assign out_bus = bus_s;

  // 3. Combinational logic between the two flops (separate process): null.
  logic comb_m, comb_n, comb_s;
  always_ff @(posedge clk_b) comb_m <= a_comb_q;
  assign comb_n = comb_m ^ en_b;
  always_ff @(posedge clk_b) comb_s <= comb_n;
  assign out_comb = comb_s;

  // 4. Combinational logic between the two flops (same process): null.
  logic ip_m, ip_s;
  always_ff @(posedge clk_b) begin
    ip_m <= a_inproc_q;
    ip_s <= ip_m & en_b;
  end
  assign out_inproc = ip_s;

  // 5. The first stage is also read by other logic: null.
  logic fan_m, fan_s, fan_y;
  always_ff @(posedge clk_b) fan_m <= a_fan_q;
  always_ff @(posedge clk_b) fan_s <= fan_m;
  always_ff @(posedge clk_b) fan_y <= fan_m | en_b;
  assign out_fan   = fan_s;
  assign out_fan_y = fan_y;
endmodule
