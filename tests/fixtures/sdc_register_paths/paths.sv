// #350: set_false_path register names (q_reg, #316) under an instance path
// with an index or a generate scope. mid holds the synchroniser u_sync (an
// msync); it is instantiated as u_top and as the array u_m[1:0], both on
// clk_b, so its input d stands for a1 and am (clk_a). The array u_arr[1:0]
// (sync), the generate loop gen_blk (two iterations, gsync) and the
// if-generate gen_if (isync) hold flops on clk_b too.
module sync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module msync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module gsync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module isync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module mid(input logic clk, input logic d, output logic q);
  msync u_sync(.clk(clk), .d(d), .q(q));
endmodule

module top(input logic clk_a, input logic clk_b, input logic d,
           output logic q1, output logic [1:0] qm, output logic [1:0] qa,
           output logic [1:0] qg, output logic qi);
  logic a1, ai;
  logic [1:0] am, aa, ag;
  always_ff @(posedge clk_a) begin
    a1 <= d;
    am <= {a1, d};
    aa <= {d, a1};
    ag <= {a1, !d};
    ai <= a1 ^ d;
  end
  mid u_top(.clk(clk_b), .d(a1), .q(q1));
  mid u_m[1:0](.clk(clk_b), .d(am), .q(qm));
  sync u_arr[1:0](.clk(clk_b), .d(aa), .q(qa));
  for (genvar i = 0; i < 2; i++) begin : gen_blk
    gsync u_sync(.clk(clk_b), .d(ag[i]), .q(qg[i]));
  end
  if (1) begin : gen_if
    isync u_gi(.clk(clk_b), .d(ai), .q(qi));
  end
endmodule
