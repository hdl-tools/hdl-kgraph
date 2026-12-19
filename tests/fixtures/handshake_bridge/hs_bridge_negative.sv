// #235 negatives: data next to a synchronized request that does not qualify
// its capture stays unsynchronized.
module hs_neg (
    input  logic       s_clk,
    input  logic       m_clk,
    input  logic       go,
    input  logic       mode,
    input  logic [7:0] payload,
    output logic [7:0] cap_free,
    output logic [7:0] cap_front,
    output logic [7:0] cap_decoded
);
  logic       req_q, sel_q;
  logic [7:0] free_q, front_q, dec_data_q;
  always_ff @(posedge s_clk) begin
    if (go) begin
      req_q      <= 1'b1;
      free_q     <= payload;
      dec_data_q <= payload;
    end
    sel_q   <= go;
    front_q <= payload;
  end

  logic req_m1, req_m2;
  always_ff @(posedge m_clk) begin
    req_m1 <= req_q;
    req_m2 <= req_m1;
  end

  // Captured with no enable at all.
  always_ff @(posedge m_clk) cap_free <= free_q;

  // The front face fed from another clock: the enable is a raw select from
  // the data's own domain, not a synchronized one.
  always_ff @(posedge m_clk) if (sel_q) cap_front <= front_q;

  // An enable register loaded from logic of the synchronized request (a
  // decode, as in a JTAG TAP's instruction register) is not counted.
  logic mode_q, dec_d, dec_q;
  always_ff @(posedge m_clk) mode_q <= mode;
  assign dec_d = req_m2 & mode_q;
  always_ff @(posedge m_clk) dec_q <= dec_d;
  always_ff @(posedge m_clk) if (dec_q) cap_decoded <= dec_data_q;
endmodule
