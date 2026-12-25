// #763: the cells that the branches of top.sv choose from.
module one #(parameter W = 1)(input logic c, d, output logic q);
  always_ff @(posedge c) q <= d;
endmodule

module two #(parameter W = 1)(input logic c, d, output logic q);
  logic m;
  always_ff @(posedge c) begin
    m <= d;
    q <= m;
  end
endmodule

module held(input logic c, rst_n, d, output logic q);
  always_ff @(posedge c or negedge rst_n)
    if (!rst_n) q <= 1'b0;
    else q <= d;
endmodule

module free(input logic c, rst_n, d, output logic q);
  always_ff @(posedge c) q <= d;
endmodule
