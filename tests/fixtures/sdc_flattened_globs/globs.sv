// #373.1: globs inside flattened get_cells names (gen_blk_*__u_sync,
// gen_blk_[01]__u_sync, gen_tri_[01]__u_sync, u_arr_*_, u_x_?_z).
module msync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module gsync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module tsync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module sync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module csync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module dsync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module usync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module mid(input logic clk, input logic d, output logic q);
  msync u_sync(.clk(clk), .d(d), .q(q));
endmodule

module xa(input logic clk, input logic d, output logic q);
  csync y_z(.clk(clk), .d(d), .q(q));
endmodule

module xb(input logic clk, input logic d, output logic q);
  dsync z(.clk(clk), .d(d), .q(q));
endmodule

module top #(
  parameter int UNK = UNKNOWN_N
)(
  input logic clk_a, input logic clk_b, input logic d,
  output logic q1, output logic [1:0] qg, output logic [2:0] qt,
  output logic [1:0] qa, output logic qx, output logic qy, output logic qu
);
  logic a1, ax, ay, au;
  logic [1:0] ag, aa;
  logic [2:0] at;
  always_ff @(posedge clk_a) begin
    a1 <= d;
    ag <= {a1, !d};
    at <= {a1, d, !d};
    aa <= {d, a1};
    ax <= !a1;
    ay <= a1 | d;
    au <= a1 ^ d;
  end
  mid u_top(.clk(clk_b), .d(a1), .q(q1));
  for (genvar i = 0; i < 2; i++) begin : gen_blk
    gsync u_sync(.clk(clk_b), .d(ag[i]), .q(qg[i]));
  end
  for (genvar k = 0; k < 3; k++) begin : gen_tri
    tsync u_sync(.clk(clk_b), .d(at[k]), .q(qt[k]));
  end
  sync u_arr[1:0](.clk(clk_b), .d(aa), .q(qa));
  xa u_x(.clk(clk_b), .d(ax), .q(qx));
  xb u_x_y(.clk(clk_b), .d(ay), .q(qy));
  for (genvar j = 0; j < UNK; j++) begin : gen_unk
    usync u_sync(.clk(clk_b), .d(au), .q(qu));
  end
endmodule
