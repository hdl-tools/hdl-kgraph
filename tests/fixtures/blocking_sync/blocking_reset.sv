// #261: reset synchronizers with blocking assignments. `r` is launched in clk_a
// and asynchronously resets s1/s2 in clk_b; s2 is the reset of q. Two stages
// from the constant make a reset synchronizer (no RDC); one does not.

// nonblocking: two stages.
module rs_nb(input logic clk_a, clk_b, req, d, output logic q);
  logic r, s1, s2;
  always_ff @(posedge clk_a) r <= req;
  always @(posedge clk_b or negedge r)
    if (!r) begin s1 <= 0; s2 <= 0; end
    else begin s1 <= 1; s2 <= s1; end
  always_ff @(posedge clk_b or negedge s2) if (!s2) q <= 0; else q <= d;
endmodule

// blocking, s2 reads s1 before it is set: two stages.
module rs_rev(input logic clk_a, clk_b, req, d, output logic q);
  logic r, s1, s2;
  always_ff @(posedge clk_a) r <= req;
  always @(posedge clk_b or negedge r)
    if (!r) begin s1 = 0; s2 = 0; end
    else begin s2 = s1; s1 = 1; end
  always_ff @(posedge clk_b or negedge s2) if (!s2) q <= 0; else q <= d;
endmodule

// blocking: s2 loads the constant, one stage.
module rs_bb(input logic clk_a, clk_b, req, d, output logic q);
  logic r, s1, s2;
  always_ff @(posedge clk_a) r <= req;
  always @(posedge clk_b or negedge r)
    if (!r) begin s1 = 0; s2 = 0; end
    else begin s1 = 1; s2 = s1; end
  always_ff @(posedge clk_b or negedge s2) if (!s2) q <= 0; else q <= d;
endmodule

// blocking then nonblocking: one stage.
module rs_bn(input logic clk_a, clk_b, req, d, output logic q);
  logic r, s1, s2;
  always_ff @(posedge clk_a) r <= req;
  always @(posedge clk_b or negedge r)
    if (!r) begin s1 = 0; s2 <= 0; end
    else begin s1 = 1; s2 <= s1; end
  always_ff @(posedge clk_b or negedge s2) if (!s2) q <= 0; else q <= d;
endmodule
