// #272: a reset synchronizer written inside a task. `r` is launched in clk_a
// and resets clk_b flops; the task's stages make it a synchronizer.

// nonblocking stages in a task: synchronized, no RDC.
module tr_nb(input logic clk_a, clk_b, req, d, output logic q);
  logic r, s1, s2;
  always_ff @(posedge clk_a) r <= req;
  task release_rst(); s1 <= 1; s2 <= s1; endtask
  always @(posedge clk_b or negedge r)
    if (!r) begin s1 <= 0; s2 <= 0; end
    else release_rst();
  always_ff @(posedge clk_b or negedge s2) if (!s2) q <= 0; else q <= d;
endmodule

// blocking, s2 reads the new s1: one stage, an RDC.
module tr_bb(input logic clk_a, clk_b, req, d, output logic q);
  logic r, s1, s2;
  always_ff @(posedge clk_a) r <= req;
  task release_rst(); s1 = 1; s2 = s1; endtask
  always @(posedge clk_b or negedge r)
    if (!r) begin s1 = 0; s2 = 0; end
    else release_rst();
  always_ff @(posedge clk_b or negedge s2) if (!s2) q <= 0; else q <= d;
endmodule
