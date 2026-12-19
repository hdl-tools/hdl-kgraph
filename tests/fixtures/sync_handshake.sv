// #190: req/ack handshake. req and ack each cross through a 2-FF
// synchronizer (n_flop); the multi-bit payload is captured in the
// destination only under the synchronized req (handshake).
module sync_handshake_top (
    input  logic       clk_s,
    input  logic       clk_d,
    input  logic       start,
    input  logic [7:0] payload,
    output logic [7:0] captured
);
  logic       req_q;
  logic [7:0] data_q;
  logic       ack_q;
  logic       ack_m, ack_s;
  logic       req_m, req_s;

  always_ff @(posedge clk_s) begin
    if (start && !ack_s) begin
      req_q  <= 1'b1;
      data_q <= payload;
    end else if (ack_s) begin
      req_q <= 1'b0;
    end
  end

  always_ff @(posedge clk_d) begin
    req_m <= req_q;
    req_s <= req_m;
  end

  logic [7:0] cap_q;
  always_ff @(posedge clk_d) begin
    if (req_s) cap_q <= data_q;
  end
  always_ff @(posedge clk_d) ack_q <= req_s;

  always_ff @(posedge clk_s) begin
    ack_m <= ack_q;
    ack_s <= ack_m;
  end

  assign captured = cap_q;
endmodule
