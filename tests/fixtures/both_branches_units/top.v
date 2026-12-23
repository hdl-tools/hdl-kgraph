module top (
    input  wire clk,
`ifdef SYNTHESIS
    inout  wire vdd,
`else
    input  wire vdd,
`endif
    output wire q
);

`ifdef TB_STUB
endmodule
`else

sub u_sub (.clk(clk), .q(q));

endmodule

`endif // TB_STUB
