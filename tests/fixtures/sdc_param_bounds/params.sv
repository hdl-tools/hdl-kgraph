// #370: loops and instance arrays bounded by parameters, localparams,
// instantiation overrides, and unknown bounds.
module psync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule
module lsync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule
module async_(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule
module msync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule
module usync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule
module gsync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module mid #(parameter int M = 2) (
    input logic clk_b, input logic d, output logic [2:0] qm);
  for (genvar i = 0; i < M; i++) begin : gen_m
    msync u_sync(.clk(clk_b), .d(d), .q(qm[i]));
  end
endmodule

module top #(parameter int N = 2, parameter int U = UNKNOWN_VAL) (
    input logic clk_a, input logic clk_b, input logic d,
    output logic [1:0] qp, output logic [1:0] ql, output logic [1:0] qa,
    output logic [2:0] qm, output logic [1:0] qu, output logic [1:0] qg);
  localparam int L = 2;
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  for (genvar i = 0; i < N; i++) begin : gen_p          // parameter bound
    psync u_sync(.clk(clk_b), .d(a_q), .q(qp[i]));
  end
  for (genvar i = 0; i < L; i++) begin : gen_l          // localparam bound
    lsync u_sync(.clk(clk_b), .d(a_q), .q(ql[i]));
  end
  async_ u_pa [L-1:0] (.clk(clk_b), .d(a_q), .q(qa));   // localparam array
  mid #(.M(3)) u_mid(.clk_b(clk_b), .d(a_q), .qm(qm));  // override M = 3
  for (genvar i = 0; i < U; i++) begin : gen_u          // unknown bound
    usync u_sync(.clk(clk_b), .d(a_q), .q(qu[i]));
  end
  for (genvar i = 0; i < 2; i++) begin : gen_blk        // literal bound
    gsync u_sync(.clk(clk_b), .d(a_q), .q(qg[i]));
  end
endmodule
